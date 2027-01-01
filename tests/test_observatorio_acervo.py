"""Acúmulo de classes entre versões: o complemento do acervo, a junção com a coleta nova e o que não pode reaparecer.

Duas classes fictícias, em rodadas separadas. Sem rede.
"""
import csv
import hashlib
import io
import json
import re
import shutil
import socket
from collections import namedtuple
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from investigacao import privacidade as p
from observatorio import acervo, coletar, exportar, fornecedores, gerar, precos, site
from observatorio.retiradas import NENHUMA, Retiradas
from tests import ficticio
from tests.ficticio import registro
from tests.test_observatorio_coletar import MATERIAIS, Fonte, _refazer_indices, _virar_byte, gravar, ler, rodar
from tests.test_observatorio_site import Leitor

A, B = 7510, 8110
Rodada = namedtuple("Rodada", "site anexos medidas tratados")


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def de_b(chave: int, **campos) -> dict:
    """Um registro da classe B, em lata de 1 kg."""
    return registro(chave, **{"codigoItemCatalogo": 200, "descricaoItem": "OUTRO ITEM", "codigoPdm": 600, "nomePdm": "OUTRO MATERIAL",
                              "codigoClasse": B, "nomeClasse": "OUTRA CLASSE", "siglaUnidadeFornecimento": "LT",
                              "capacidadeUnidadeFornecimento": 1.0, "siglaUnidadeMedida": "KG", "dataCompra": "2025-07-01", **campos})


REGISTROS_DE_A = [r for r in ficticio.registros() if r["codigoClasse"] == A]
# Na classe B estão a distribuidora, que tem nome, e duas pessoas que também vendem na classe A.
REGISTROS_DE_B = [*(de_b(chave) for chave in range(201, 206)),
                  de_b(206, niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["pf"]),
                  de_b(207, niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["pf"]),
                  de_b(208, niFornecedor=ficticio.MEI, nomeFornecedor=f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}")]


def carga(registros: list[dict], *classes: int, dia: str = "2026-11-13", **campos) -> exportar.Carga:
    totais = {pdm: sum(1 for r in registros if str(r["codigoPdm"]) == pdm) for pdm in ("500", "600")}
    return exportar.Carga([registros], f"{dia}T04:06:22Z", f"{dia}T04:14:12Z", classes=frozenset(classes),
                          totais_por_pdm={pdm: total for pdm, total in totais.items() if total}, **campos)


def cadastro(mes: str = "2026-11", **socios) -> fornecedores.CadastroDoMes:
    """O cadastro fictício, com outro mês ou outro quadro de sócios."""
    return replace(ficticio.cadastro(), mes=mes, socios={**ficticio.SOCIOS, **{raiz.lstrip("_"): v for raiz, v in socios.items()}})


def publicar(pasta: Path, da_coleta: exportar.Carga, do_mes: fornecedores.CadastroDoMes, base: Path | None = None,
             pedidos: Retiradas = NENHUMA) -> Rodada:
    """Uma rodada inteira: gera o site e prepara a versão, somando à base se houver uma."""
    anterior = coletar.carregar_base(base) if base else None
    medidas = gerar.gerar(da_coleta, do_mes, pasta / "site", anterior=anterior, pedidos=pedidos)
    tratados = gerar.tratar(da_coleta, do_mes, anterior, pedidos)
    coletar.preparar_release(pasta / "site", pasta / "anexos", tratados)
    return Rodada(pasta / "site", pasta / "anexos", medidas, tratados)


@pytest.fixture(scope="module")
def so_a(tmp_path_factory) -> Rodada:
    return publicar(tmp_path_factory.mktemp("a"), carga(REGISTROS_DE_A, A), cadastro())


@pytest.fixture(scope="module")
def so_b(tmp_path_factory) -> Rodada:
    return publicar(tmp_path_factory.mktemp("b"), carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12"))


@pytest.fixture(scope="module")
def a_mais_b(tmp_path_factory, so_a) -> Rodada:
    """Rodada 2: a coleta traz só a classe B, com o cadastro do mês seguinte, e a A é mantida."""
    return publicar(tmp_path_factory.mktemp("ab"), carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12"), so_a.anexos)


def dados(pasta: Path) -> dict[str, bytes]:
    return {a.relative_to(pasta).as_posix(): a.read_bytes() for a in (pasta / "dados").rglob("*") if a.is_file()}


def da_classe(rodada: Rodada, classe: int) -> dict[str, bytes]:
    """Parquet, JSON, CSV e página do material de uma classe."""
    pdm = {A: "500", B: "600"}[classe]
    arquivos = {nome: conteudo for nome, conteudo in dados(rodada.site).items()
                if nome.startswith(f"dados/parquet/classe-{classe}/") or nome in (f"dados/pdm/{pdm}.json", f"dados/csv/{pdm}.csv")}
    return {**arquivos, "pagina": (rodada.site / "material" / f"{pdm}.html").read_bytes()}


def com_o_mes(arquivos: dict[str, bytes], antes: str, depois: str) -> dict[str, bytes]:
    """Os arquivos de uma classe com outro mês de cadastro no JSON e na página, e nada mais mudado."""
    def no_texto(mes: str) -> bytes:
        return f"cadastro do CNPJ de {mes[5:]}/{mes[:4]}".encode()
    return {nome: conteudo.replace(f'"cadastro_do_cnpj":"{antes}"'.encode(), f'"cadastro_do_cnpj":"{depois}"'.encode())
            .replace(no_texto(antes), no_texto(depois)) for nome, conteudo in arquivos.items()}


def linhas_de(pasta: Path) -> dict[int, dict]:
    return {linha["registro"]: linha for a in sorted(pasta.rglob("*.parquet")) if not a.name.startswith("acervo")
            for linha in pq.ParquetFile(a).read().to_pylist()}


def grupo_de(rodada: Rodada, pdm: str) -> dict:
    return ler(rodada.site / "dados" / "pdm" / f"{pdm}.json")["codigos"][0]["unidades"][0]


def sem_nome(rodada: Rodada, pdm: str) -> dict[str, tuple[int, int]]:
    return {f["classe"]: (f["fornecedores"], f["precos"]) for f in grupo_de(rodada, pdm)["quem_fornece"]["sem_nome"]}


def segredos_em(pasta: Path, segredos=(*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS)) -> list[str]:
    """Procura direto nos arquivos, sem passar pela `Guarda`. Do Parquet, também nos metadados e nos bytes."""
    pontuados = [site.cnpj(s) for s in segredos if len(s) == 14] + [site.cnpj(s)[:10] for s in segredos if len(s) == 14]
    achados = []
    for caminho in (a for a in pasta.rglob("*") if a.is_file()):
        if caminho.suffix == ".parquet":
            arquivo = pq.ParquetFile(caminho)
            texto = f"{arquivo.read().to_pylist()} {arquivo.metadata.metadata}"
            achados += [f"{caminho.name}: bytes" for s in segredos if s.encode() in caminho.read_bytes()]
        else:
            texto = re.sub(r'"sha256":"[0-9a-f]{64}"', "", ficticio.texto_do_arquivo(caminho))
        achados += [f"{caminho.name}: {s}" for s in (*segredos, *pontuados) if s.upper() in texto.upper()]
    return achados


# ---------- os dois anexos ----------

def test_complemento_so_tem_o_que_o_site_ja_mostra_e_nenhum_identificador(so_a):
    tabela = acervo.ler_tabela(so_a.anexos / acervo.COMPLEMENTO, acervo.ESQUEMA)
    assert set(tabela.column_names) == {"registro", "nome_da_unidade_compradora", "nome_do_municipio", "descricao", "nome_do_pdm",
                                        "nome_da_classe", "capacidade", "marca_omitida", "fornecedor_ressalva"}
    assert set(tabela.column("registro").to_pylist()) == {r["idItemCompra"] for r in REGISTROS_DE_A}
    classes = ler(so_a.anexos / acervo.CLASSES)
    assert set(classes) == {"versao", "retiradas", "classes", "fornecedores_sem_nome"} and classes["retiradas"] is False
    # Nada numera quem ficou sem nome: por grupo e classe sai só a quantidade.
    assert all(set(item) == {"codigo", "unidade", "classe", "fornecedores"} for item in classes["fornecedores_sem_nome"])
    assert segredos_em(so_a.anexos) == []


def test_contagem_guardada_e_a_mesma_que_a_pagina_mostra(so_a):
    guardada = {item["classe"]: item["fornecedores"] for item in ler(so_a.anexos / acervo.CLASSES)["fornecedores_sem_nome"]}
    assert guardada == {classe: quantos for classe, (quantos, _) in sem_nome(so_a, "500").items()}
    assert guardada[p.PESSOA_FISICA] == 2 and sem_nome(so_a, "500")[p.PESSOA_FISICA] == (2, 3)  # duas pessoas, três preços


def test_origem_de_cada_classe_vai_com_a_versao(a_mais_b):
    por_classe = {item["classe"]: item for item in ler(a_mais_b.anexos / acervo.CLASSES)["classes"]}
    assert {classe: (item["coleta_fim"][:10], item["cadastro_do_cnpj"], item["totais_por_pdm"]) for classe, item in por_classe.items()} == {
        A: ("2026-11-13", "2026-12", {"500": 58}), B: ("2026-12-20", "2026-12", {"600": 8})}


# ---------- rodada 2 com outra classe ----------

def test_a_segunda_rodada_tem_as_duas_classes_inteiras(a_mais_b, so_a, so_b):
    esperados = {r["idItemCompra"] for r in REGISTROS_DE_A + REGISTROS_DE_B}
    assert set(linhas_de(a_mais_b.site)) == set(linhas_de(a_mais_b.anexos)) == esperados
    # Cada classe sai com os mesmos bytes de quando é publicada sozinha: Parquet, JSON, CSV e página. Na mantida só muda
    # o mês do cadastro, porque quem tem nome nela foi conferido de novo.
    assert da_classe(a_mais_b, A) == com_o_mes(da_classe(so_a, A), "2026-11", "2026-12") and len(da_classe(so_a, A)) == 5
    assert sum(conteudo != da_classe(so_a, A)[nome] for nome, conteudo in da_classe(a_mais_b, A).items()) == 2
    assert da_classe(a_mais_b, B) == da_classe(so_b, B) and len(da_classe(so_b, B)) == 4
    assert coletar.verificar_release(a_mais_b.anexos)["registros"] == len(esperados)


def test_acumular_da_no_mesmo_que_coletar_tudo_de_uma_vez(tmp_path, so_a):
    de_uma_vez = publicar(tmp_path / "tudo", carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), cadastro())
    em_duas = publicar(tmp_path / "duas", carga(REGISTROS_DE_B, B), cadastro(), so_a.anexos)
    for classe in (A, B):
        assert da_classe(em_duas, classe) == da_classe(de_uma_vez, classe)
    assert ler(em_duas.site / "dados/indice.json")["materiais"] == ler(de_uma_vez.site / "dados/indice.json")["materiais"]
    assert (em_duas.anexos / acervo.COMPLEMENTO).read_bytes() == (de_uma_vez.anexos / acervo.COMPLEMENTO).read_bytes()
    assert (em_duas.anexos / acervo.CLASSES).read_bytes() == (de_uma_vez.anexos / acervo.CLASSES).read_bytes()


def test_conciliacao_fecha_e_diz_de_onde_veio_cada_material(a_mais_b, so_a):
    conciliacao = ler(a_mais_b.site / "dados/conciliacao.json")
    assert conciliacao["fechou"] is True
    assert {linha["pdm"]: (linha["origem"], linha["registros_de_entrada"], linha["registros_gravados"], linha["fechou"])
            for linha in conciliacao["por_pdm"]} == {"500": ("versão anterior", 58, 58, True), "600": ("coleta", 8, 8, True)}
    # O valor da parte mantida é o que a versão anterior declarou, refeito aqui a partir dos registros de origem.
    valor = sum(Decimal(str(r["precoUnitario"])) * Decimal(str(r["quantidade"])) for r in REGISTROS_DE_A if r["precoUnitario"] is not None)
    origens = conciliacao["origens"]
    assert (origens["versão anterior"]["registros"], Decimal(origens["versão anterior"]["valor"])) == (58, valor)
    assert Decimal(ler(so_a.site / "dados/conciliacao.json")["valor_gravado"]) == valor
    assert origens["coleta"]["registros"] == 8 and conciliacao["registros_gravados"] == conciliacao["linhas_lidas"] == 66
    assert Decimal(conciliacao["valor_gravado"]) == valor + Decimal(origens["coleta"]["valor"])


def test_manifesto_e_indice_dizem_o_que_foi_mantido(a_mais_b, so_a):
    manifesto, indice = ler(a_mais_b.site / "dados/manifesto.json"), ler(a_mais_b.site / "dados/indice.json")
    assert [(c["classe"], c["origem"], c["coleta_fim"][:10], c["cadastro_do_cnpj"], c["registros"]) for c in manifesto["classes"]] == [
        (A, "versão anterior", "2026-11-13", "2026-12", 58), (B, "coleta", "2026-12-20", "2026-12", 8)]
    da_base = {"sha256": hashlib.sha256((so_a.anexos / coletar.INDICE).read_bytes()).hexdigest(), "classes": 1, "registros": 58}
    for arquivo in (manifesto, indice, ler(a_mais_b.anexos / coletar.INDICE)):
        assert arquivo["versao_anterior"] == da_base
        assert (arquivo["coleta_inicio"][:10], arquivo["coleta_fim"][:10]) == ("2026-11-13", "2026-12-20")
        assert arquivo["cadastro_do_cnpj"] == "2026-12"
    assert indice["cadastros_do_cnpj"] == ["2026-12"]
    assert [(m["pdm"], m["registros"]) for m in indice["materiais"]] == [("500", 58), ("600", 8)]
    no_disco = {nome: hashlib.sha256(conteudo).hexdigest() for nome, conteudo in dados(a_mais_b.site).items()}
    no_disco.pop("dados/manifesto.json")
    assert {a["arquivo"]: a["sha256"] for a in manifesto["arquivos"]} == no_disco


def test_paginas_dizem_a_data_e_o_cadastro_de_cada_classe(a_mais_b):
    paginas = {nome: (a_mais_b.site / nome).read_text(encoding="utf-8") for nome in
               ("index.html", "materiais.html", "dados.html", "metodologia.html", "material/500.html", "material/600.html")}
    for conteudo in paginas.values():
        Leitor(conteudo)  # tudo o que abre fecha
    assert "Última coleta: 13/11/2026. Fornecedores conferidos no cadastro do CNPJ de 12/2026." in paginas["material/500.html"]
    assert "Última coleta: 20/12/2026. Fornecedores conferidos no cadastro do CNPJ de 12/2026." in paginas["material/600.html"]
    for nome in ("index.html", "materiais.html", "dados.html", "metodologia.html"):
        assert "cadastro do CNPJ de 12/2026" in paginas[nome] and "conforme a classe" not in paginas[nome]
    assert "58 registros são de coletas anteriores" in paginas["index.html"]
    assert 'id="classes"' in paginas["dados.html"] and "13/11/2026" in paginas["dados.html"]
    metodologia = " ".join(paginas["metodologia.html"].split())
    assert "1 classe foi mantida de uma publicação anterior" in metodologia and "Dos gravados, 58 são de classes mantidas" in metodologia
    assert "Quem tem nome numa classe mantida é conferido de novo no cadastro usado a cada geração" in metodologia


def test_cadastro_mais_antigo_que_o_da_base_nao_faz_o_mes_voltar(tmp_path):
    """Quem tem nome em A já tinha sido conferido em dezembro. A rodada com o cadastro de novembro só pode tirar nomes."""
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A), cadastro("2026-12"))
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro("2026-11"), base.anexos)
    manifesto = ler(segunda.site / "dados/manifesto.json")
    assert {c["classe"]: c["cadastro_do_cnpj"] for c in manifesto["classes"]} == {A: "2026-12", B: "2026-11"}
    assert (manifesto["cadastro_do_cnpj"], manifesto["cadastros_do_cnpj"]) == (None, ["2026-11", "2026-12"])
    for nome in ("index.html", "materiais.html", "dados.html", "metodologia.html"):
        assert "cadastro do CNPJ de 11/2026 ou 12/2026, conforme a classe" in (segunda.site / nome).read_text(encoding="utf-8")


def test_sem_base_nada_muda_nos_arquivos_nem_nas_paginas(so_a):
    for nome in ("manifesto", "indice", "conciliacao"):
        assert not {"versao_anterior", "cadastros_do_cnpj", "classes", "origens"} & ler(so_a.site / f"dados/{nome}.json").keys()
    assert "origem" not in ler(so_a.site / "dados/conciliacao.json")["por_pdm"][0]
    assert not re.search("mantida|anteriores|conforme a classe|id=\"classes\"", "".join(
        a.read_text(encoding="utf-8") for a in so_a.site.glob("*.html")))
    assert "versao_anterior" not in so_a.medidas and so_a.medidas["fornecedores"] == 16


def test_medidas_nao_somam_quem_esta_sem_nome_nas_duas_partes(a_mais_b):
    """A pessoa física e o MEI de B também vendem em A. Um total de distintos contaria cada um duas vezes."""
    medidas = a_mais_b.medidas
    assert "fornecedores" not in medidas and medidas["fornecedores_da_coleta"] == 3
    assert medidas["fornecedores_por_classe_da_coleta"] == {p.PESSOA_JURIDICA: 1, p.PESSOA_FISICA: 1, p.MEI: 1}
    mantido = medidas["versao_anterior"]
    assert (mantido["classes_mantidas"], mantido["classes_substituidas"], mantido["registros_mantidos"]) == ([A], [], 58)
    assert mantido["fornecedores_com_nome"] == 3 and mantido["perderam_o_nome"] == {"fornecedores": 0, "registros": 0, "marcas": 0}


# ---------- rodada que coleta de novo uma classe ----------

NOVOS_DE_A = [registro(chave, precoUnitario=20.0) for chave in range(301, 326)] + [REGISTROS_DE_A[0]]


def test_classe_coletada_de_novo_e_trocada_inteira(tmp_path, a_mais_b):
    terceira = publicar(tmp_path / "3", carga(NOVOS_DE_A, A, dia="2026-12-28"), cadastro("2026-12"), a_mais_b.anexos)
    sozinha = publicar(tmp_path / "s", carga(NOVOS_DE_A, A, dia="2026-12-28"), cadastro("2026-12"))
    linhas = linhas_de(terceira.anexos)
    assert {chave for chave, linha in linhas.items() if linha["classe"] == A} == {r["idItemCompra"] for r in NOVOS_DE_A}
    assert da_classe(terceira, A) == da_classe(sozinha, A)  # nada da coleta antiga de A entra nas contas
    assert da_classe(terceira, B) == da_classe(a_mais_b, B)
    mantido = terceira.medidas["versao_anterior"]
    assert (mantido["classes_mantidas"], mantido["classes_substituidas"]) == ([B], [A])
    assert ler(terceira.site / "dados/conciliacao.json")["fechou"] is True
    assert coletar.verificar_release(terceira.anexos)["registros"] == 26 + 8
    # A data e o cadastro de B continuam os da rodada em que ela foi coletada.
    assert [(c["classe"], c["coleta_fim"][:10]) for c in ler(terceira.site / "dados/manifesto.json")["classes"]] == [
        (A, "2026-12-28"), (B, "2026-12-20")]


def test_classe_pedida_que_volta_vazia_sai_do_acervo(tmp_path, a_mais_b):
    terceira = publicar(tmp_path, carga(NOVOS_DE_A, A, B), cadastro(), a_mais_b.anexos)
    assert {linha["classe"] for linha in linhas_de(terceira.anexos).values()} == {A}
    assert not (terceira.site / "material" / "600.html").exists()
    assert terceira.medidas["versao_anterior"]["classes_substituidas"] == [A, B]


def test_base_toda_substituida_da_o_site_da_coleta_sozinha(tmp_path, so_a):
    segunda = publicar(tmp_path / "2", carga(NOVOS_DE_A, A), cadastro(), so_a.anexos)
    sozinha = publicar(tmp_path / "s", carga(NOVOS_DE_A, A), cadastro())
    # As novidades de dados.html contam as duas publicações, e por isso ela fica fora da comparação.
    paginas = lambda rodada: {a.relative_to(rodada.site): a.read_bytes() for a in rodada.site.rglob("*.html") if a.name != "dados.html"}
    assert da_classe(segunda, A) == da_classe(sozinha, A) and paginas(segunda) == paginas(sozinha)


@pytest.mark.parametrize("registros,classes", [
    ([registro(301)], []),                                                    # parte da classe A, pedida por PDM ou código
    ([*REGISTROS_DE_B, registro(301)], [B]),                                  # a fonte devolveu um registro de A na coleta de B
    ([*REGISTROS_DE_B, de_b(301, codigoPdm=500)], [B]),                       # o material 500 mudou para a classe B
    ([*REGISTROS_DE_B, de_b(1)], [B]),                                        # um registro de A agora está num material de B
    ([*REGISTROS_DE_B, de_b(301, codigoItemCatalogo=100)], [B]),              # o código 100 mudou de material
], ids=["parte-da-classe", "registro-de-outra-classe", "pdm", "registro", "codigo"])
def test_classe_mantida_nunca_se_mistura_com_a_coleta(tmp_path, so_a, registros, classes):
    with pytest.raises(acervo.AcumuloInvalido, match=f": {A}\\. .*--classe"):
        gerar.gerar(carga(registros, *classes), cadastro(), tmp_path / "site", anterior=coletar.carregar_base(so_a.anexos))
    assert list(tmp_path.iterdir()) == []


def test_material_dividido_entre_classe_trocada_e_mantida_e_recusado(tmp_path):
    base = publicar(tmp_path / "1", carga([*REGISTROS_DE_A, *REGISTROS_DE_B, de_b(209, codigoPdm=500, codigoItemCatalogo=300)], A, B), cadastro())
    novos = [registro(301, codigoPdm=501, codigoItemCatalogo=101)]  # a coleta nova de A nem traz mais o material 500
    with pytest.raises(acervo.AcumuloInvalido, match=str(B)):
        gerar.gerar(carga(novos, A), cadastro(), tmp_path / "site", anterior=coletar.carregar_base(base.anexos))


# ---------- privacidade entre rodadas ----------

def test_nenhum_mascarado_aparece_no_site_nem_na_versao(a_mais_b):
    assert segredos_em(a_mais_b.site) == [] and segredos_em(a_mais_b.anexos) == []


def test_quem_a_coleta_nova_mascara_perde_o_nome_na_classe_mantida(tmp_path, so_a):
    """Em dezembro, a distribuidora tem um sócio só. Ela tinha nome em A, e a coleta de dezembro só traz B."""
    assert ficticio.DISTRIBUIDORA in str(linhas_de(so_a.anexos))
    segunda = publicar(tmp_path, carga(REGISTROS_DE_B, B), cadastro("2026-12", _33444555=[1, "2"]), so_a.anexos)
    antes, depois = linhas_de(so_a.anexos), linhas_de(segunda.anexos)
    dela = {chave for chave, linha in antes.items() if linha["fornecedor_documento"] == ficticio.DISTRIBUIDORA}
    assert len(dela) > 30
    for chave in antes:
        esperado = {"fornecedor_classe": p.UMA_PESSOA, "fornecedor_documento": None, "fornecedor_nome": None} if chave in dela else {}
        assert depois[chave] == {**antes[chave], **esperado}  # nada mais muda na linha
    assert segredos_em(tmp_path, (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, "DISTRIBUIDORA", ficticio.DISTRIBUIDORA)) == []
    # Ela era contada à parte dos que já não tinham nome: a contagem de distintos sobe de um, e os preços, dos dela.
    (antes_f, antes_p), (depois_f, depois_p) = sem_nome(so_a, "500")[p.UMA_PESSOA], sem_nome(segunda, "500")[p.UMA_PESSOA]
    assert (antes_f, antes_p) == (1, 1) and (depois_f, depois_p) == (2, 35)
    novo, velho = grupo_de(segunda, "500")["quem_fornece"], grupo_de(so_a, "500")["quem_fornece"]
    assert (novo["fornecedores"], novo["precos"]) == (velho["fornecedores"], velho["precos"])
    assert segunda.medidas["versao_anterior"]["perderam_o_nome"] == {"fornecedores": 1, "registros": len(dela), "marcas": 0}
    planilha = csv.DictReader(io.StringIO((segunda.site / "dados/csv/500.csv").read_text(encoding="utf-8-sig"), newline=""), delimiter=";")
    assert {linha["fornecedor"] for linha in planilha if int(linha["registro"]) in dela} == {p.UMA_PESSOA}
    # E a versão nova serve de base para a seguinte, com a contagem certa.
    assert coletar.carregar_base(segunda.anexos).distintos[(100, "CX 50 UN")][p.UMA_PESSOA] == 2


def test_contagem_do_acumulo_e_a_de_quem_conta_com_os_identificadores(tmp_path, so_a):
    """Com o cadastro novo desde o começo, a contagem feita com os identificadores dá o mesmo número."""
    novo = cadastro("2026-12", _33444555=[1, "2"])
    acumulada = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), novo, so_a.anexos)
    direta = publicar(tmp_path / "d", carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), novo)
    for pdm in ("500", "600"):
        assert sem_nome(acumulada, pdm) == sem_nome(direta, pdm)
        assert grupo_de(acumulada, pdm)["quem_fornece"]["com_nome"] == grupo_de(direta, pdm)["quem_fornece"]["com_nome"]


OUTRA_FILIAL = ficticio.cnpj("334445550002")


def test_filial_que_a_coleta_nova_mascara_tira_o_nome_da_matriz_mantida(tmp_path, so_a):
    novos = [de_b(201, niFornecedor=OUTRA_FILIAL, nomeFornecedor=f"33.444.555 {ficticio.NOMES_SECRETOS['filial']}")]
    segunda = publicar(tmp_path, carga(novos, B), cadastro(), so_a.anexos)
    assert ficticio.DISTRIBUIDORA not in str(linhas_de(segunda.anexos))
    assert linhas_de(segunda.anexos)[1]["fornecedor_classe"] == p.MEI
    assert segredos_em(tmp_path, (*ficticio.PALAVRAS_SECRETAS, "DISTRIBUIDORA", ficticio.DISTRIBUIDORA, OUTRA_FILIAL)) == []


def test_marca_que_passa_a_identificar_alguem_sai_das_duas_partes(tmp_path):
    """A razão social que a versão anterior mostrava estava na marca de outro fornecedor, nas duas classes."""
    marca = "Distribuidora Modelo Ltda"
    de_a = [registro(1), registro(2, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A", marca=marca),
            registro(3, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A", marca="OUTRA")]
    base = publicar(tmp_path / "1", carga(de_a, A), cadastro())
    assert linhas_de(base.anexos)[2]["marca"] == marca
    # Em dezembro a compra e o cadastro trazem outra razão social; só a versão anterior conhece a antiga.
    novo = replace(cadastro("2026-12", _33444555=[1, "2"]), ler_razoes_sociais=lambda basicos: {})
    novos = [de_b(201, nomeFornecedor="NOVA RAZAO SECRETA LTDA"),
             de_b(202, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A", marca=marca)]
    segunda = publicar(tmp_path / "2", carga(novos, B), novo, base.anexos)
    linhas = linhas_de(segunda.anexos)
    assert (linhas[2]["marca"], linhas[202]["marca"], linhas[3]["marca"]) == (None, None, "OUTRA")
    assert segunda.medidas["versao_anterior"]["perderam_o_nome"] == {"fornecedores": 1, "registros": 1, "marcas": 2}
    assert segunda.medidas["marcas_omitidas"] == 2
    assert segredos_em(tmp_path / "2", ("MODELO", "SECRETA", ficticio.DISTRIBUIDORA)) == []


def test_quem_estava_sem_nome_continua_sem_nome_na_classe_mantida(tmp_path):
    de_um_socio = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A), cadastro(_33444555=[1, "2"]))
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro("2026-12"), de_um_socio.anexos)
    linhas = linhas_de(segunda.anexos)
    assert linhas[201]["fornecedor_documento"] == ficticio.DISTRIBUIDORA  # em B, com o cadastro novo, ela tem nome
    assert all(linha["fornecedor_documento"] != ficticio.DISTRIBUIDORA for linha in linhas.values() if linha["classe"] == A)
    assert da_classe(segunda, A) == com_o_mes(da_classe(de_um_socio, A), "2026-11", "2026-12")


NOME_NOVO = "ZULMIRA ESCONDIDA DE EXEMPLO"


def da_industria(**campos) -> fornecedores.CadastroDoMes:
    """O cadastro de dezembro em que a indústria, que só vende na classe A, não é mais uma sociedade."""
    return replace(cadastro("2026-12"), **campos)


@pytest.mark.parametrize("novo,classe", [
    (da_industria(natureza={**ficticio.NATUREZA, "22333444": "2062"}, socios={**ficticio.SOCIOS, "22333444": [1, "2"]}), p.UMA_PESSOA),
    (da_industria(natureza={**ficticio.NATUREZA, "22333444": "2135"}), p.MEI),
    (da_industria(opcao_mei={**ficticio.OPCAO_MEI, "22333444": "S"}), p.MEI),
    (da_industria(ler_razoes_sociais=lambda _: ficticio.razoes({"22333444": f"22.333.444 {NOME_NOVO}"})), p.MEI),
    (da_industria(natureza={raiz: n for raiz, n in ficticio.NATUREZA.items() if raiz != "22333444"}), p.SEM_CONFIRMACAO),
    (da_industria(repetidos=frozenset({"22333444"})), p.SEM_CONFIRMACAO),
], ids=["um-socio", "empresario-individual", "mei", "razao-social", "fora-da-base", "repetido"])
def test_cadastro_novo_tira_o_nome_de_quem_so_esta_na_classe_mantida(tmp_path, so_a, novo, classe):
    assert not any(r["niFornecedor"] == ficticio.INDUSTRIA for r in REGISTROS_DE_B)  # a coleta nova não diz nada dela
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), novo, so_a.anexos)
    antes, depois = linhas_de(so_a.anexos), linhas_de(segunda.anexos)
    dela = {chave for chave, linha in antes.items() if linha["fornecedor_documento"] == ficticio.INDUSTRIA}
    assert len(dela) == 5
    # A marca destas linhas é MARCA EXEMPLO, e uma palavra em comum com o nome de quem o perdeu basta para ela sair.
    mascarada = {"fornecedor_classe": classe, "fornecedor_documento": None, "fornecedor_nome": None, "marca": None}
    for chave in antes:
        esperado = mascarada if chave in dela else {}
        assert depois[chave] == {**antes[chave], **esperado}
    assert segunda.medidas["versao_anterior"]["perderam_o_nome"] == {"fornecedores": 1, "registros": 5, "marcas": 5}
    assert segredos_em(tmp_path, (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, "INDUSTRIA", ficticio.INDUSTRIA, "ZULMIRA")) == []
    assert ler(segunda.site / "dados/conciliacao.json")["fechou"] is True
    # A contagem é a de quem conta com os identificadores, coletando tudo com o cadastro novo.
    direta = publicar(tmp_path / "d", carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), novo)
    assert grupo_de(segunda, "500")["quem_fornece"] == grupo_de(direta, "500")["quem_fornece"]
    assert sem_nome(segunda, "500")[classe][0] == sem_nome(so_a, "500")[classe][0] + 1


def test_cadastro_novo_tira_o_nome_de_todas_as_filiais_mantidas(tmp_path):
    de_a = [registro(1), registro(2), registro(3, niFornecedor=OUTRA_FILIAL),
            registro(4, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A")]
    base = publicar(tmp_path / "1", carga(de_a, A), cadastro())
    assert OUTRA_FILIAL in str(linhas_de(base.anexos))
    da_b = [de_b(201, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A")]
    segunda = publicar(tmp_path / "2", carga(da_b, B), cadastro("2026-12", _33444555=[1, "2"]), base.anexos)
    assert {chave: linha["fornecedor_classe"] for chave, linha in linhas_de(segunda.anexos).items()} == {
        1: p.UMA_PESSOA, 2: p.UMA_PESSOA, 3: p.UMA_PESSOA, 4: p.PESSOA_JURIDICA, 201: p.PESSOA_JURIDICA}
    assert sem_nome(segunda, "500") == {p.UMA_PESSOA: (2, 3)}  # cada CNPJ conta como um, e a matriz tem dois preços
    assert segunda.medidas["versao_anterior"]["perderam_o_nome"] == {"fornecedores": 2, "registros": 3, "marcas": 0}
    assert segredos_em(tmp_path / "2", ("DISTRIBUIDORA", ficticio.DISTRIBUIDORA, OUTRA_FILIAL)) == []


def test_nome_que_so_o_cadastro_novo_traz_tambem_sai_das_marcas(tmp_path):
    """A razão social nova é o nome de uma pessoa e já estava na marca de outro fornecedor."""
    marca = NOME_NOVO.title()
    de_a = [registro(1, marca=marca), registro(2, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A", marca="Zulmira")]
    base = publicar(tmp_path / "1", carga(de_a, A), cadastro())
    novo = da_industria(natureza={**ficticio.NATUREZA, "22333444": "2135"},
                        ler_razoes_sociais=lambda _: ficticio.razoes({**ficticio.RAZOES_SOCIAIS, "22333444": NOME_NOVO}))
    segunda = publicar(tmp_path / "2", carga([de_b(201, marca=marca), de_b(202)], B), novo, base.anexos)
    assert {chave: linha["marca"] for chave, linha in linhas_de(segunda.anexos).items()} == {
        1: None, 2: None, 201: None, 202: "MARCA EXEMPLO"}
    assert segredos_em(tmp_path / "2", ("ZULMIRA", "INDUSTRIA", ficticio.INDUSTRIA)) == []


def test_quem_continua_com_nome_fica_com_o_da_coleta_dele(tmp_path, so_a):
    """O cadastro de dezembro traz outra razão social. A classe mantida mostra a da compra dela, já conferida em dezembro."""
    novo = replace(cadastro("2026-12"), ler_razoes_sociais=lambda _: ficticio.razoes({**ficticio.RAZOES_SOCIAIS, "33444555": "OUTRO NOME LTDA"}))
    segunda = publicar(tmp_path, carga([de_b(201, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A")], B), novo,
                       so_a.anexos)
    assert da_classe(segunda, A) == com_o_mes(da_classe(so_a, A), "2026-11", "2026-12")


def test_razoes_sociais_sao_lidas_uma_vez_so(tmp_path, so_a):
    """São 10 arquivos grandes: a leitura da coleta nova já traz quem tem nome nas classes mantidas."""
    dezembro = ficticio.Cadastro()
    gerar.tratar(carga(REGISTROS_DE_B, B), dezembro.do_mes(), coletar.carregar_base(so_a.anexos))
    assert dezembro.pedidos == [frozenset({"22333444", "33444555", "77888999"})]


def test_nome_mantido_que_contem_o_de_um_mascarado_nao_para_a_geracao(tmp_path):
    """Um nome mascarado que faz parte da razão social de quem pode aparecer não é vazamento, também na parte mantida."""
    nome = "FULANA SECRETA DE EXEMPLO COMERCIO S.A."
    com_nome = replace(cadastro(), ler_razoes_sociais=lambda basicos: ficticio.razoes({"22333444": nome}))
    base = publicar(tmp_path / "1", carga([registro(1, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor=nome)], A), com_nome)
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro(), base.anexos)
    assert linhas_de(segunda.anexos)[1]["fornecedor_nome"] == nome


def test_orgao_com_o_nome_de_um_mascarado_nao_para_a_geracao(tmp_path):
    """O órgão pode estar na parte mantida, na coleta nova ou nas duas. O nome só sai dentro do nome dele."""
    escola = f"ESCOLA {ficticio.NOMES_SECRETOS['pf']}"
    base = publicar(tmp_path / "1", carga([registro(1, nomeUasg=escola)], A), cadastro())
    for numero, novos in enumerate((REGISTROS_DE_B, [*REGISTROS_DE_B, de_b(209, nomeUasg=escola)]), start=2):
        rodada = publicar(tmp_path / str(numero), carga(novos, B), cadastro(), base.anexos)
        assert escola in (rodada.site / "dados/csv/500.csv").read_text(encoding="utf-8")
        for caminho in (a for a in rodada.site.rglob("*") if a.suffix in (".csv", ".html", ".json", ".xml")):
            texto = caminho.read_text(encoding="utf-8").upper().replace(escola, "")
            assert not any(palavra in texto for palavra in ficticio.PALAVRAS_SECRETAS), caminho.name


def test_rodada_sem_cadastro_so_tira_o_nome_de_quem_ela_traz(tmp_path, so_a):
    segunda = publicar(tmp_path, carga(REGISTROS_DE_B, B), fornecedores.SEM_CADASTRO, so_a.anexos)
    linhas = linhas_de(segunda.anexos)
    assert linhas[1]["fornecedor_classe"] == p.SEM_CONFIRMACAO and ficticio.DISTRIBUIDORA not in str(linhas)
    assert linhas[31]["fornecedor_documento"] == ficticio.INDUSTRIA  # não está em B, e o cadastro de novembro a confirmou
    manifesto = ler(segunda.site / "dados/manifesto.json")
    assert (manifesto["cadastro_do_cnpj"], manifesto["cadastros_do_cnpj"]) == (None, ["2026-11"])
    assert "não usado" in (segunda.site / "dados.html").read_text(encoding="utf-8")


def test_vazamento_na_parte_mantida_para_a_geracao(tmp_path, so_a, monkeypatch):
    """Se a regra que tira o nome falhasse, a varredura com a guarda das duas partes ainda pararia tudo."""
    def sem_tirar(mantidas, distintos, novas, juntos, *_):
        return replace(juntos, distintos_mantidos=distintos), {}
    monkeypatch.setattr(acervo, "mascarar_mantidas", sem_tirar)
    with pytest.raises(exportar.DadoPessoalNaSaida) as erro:
        gerar.gerar(carga(REGISTROS_DE_B, B), cadastro("2026-12", _33444555=[1, "2"]), tmp_path / "site",
                    anterior=coletar.carregar_base(so_a.anexos))
    assert "DISTRIBUIDORA" not in str(erro.value) and list(tmp_path.iterdir()) == []


# ---------- base que não serve ----------

@pytest.fixture
def base(so_a, tmp_path) -> Path:
    return Path(shutil.copytree(so_a.anexos, tmp_path / "base"))


def _mudar_classes(pasta: Path, mudar) -> None:
    conteudo = ler(pasta / acervo.CLASSES)
    mudar(conteudo)
    gravar(pasta / acervo.CLASSES, conteudo)


def _mudar_complemento(pasta: Path, chave: int, **campos) -> None:
    linhas = pq.ParquetFile(pasta / acervo.COMPLEMENTO).read().to_pylist()
    next(linha for linha in linhas if linha["registro"] == chave).update(campos)
    pq.write_table(pa.Table.from_pylist(linhas, schema=acervo.ESQUEMA), pasta / acervo.COMPLEMENTO)


@pytest.mark.parametrize("estrago", [
    lambda b: _virar_byte(b / "classe-7510-2026.parquet"),
    lambda b: _virar_byte(b / acervo.COMPLEMENTO),
    lambda b: _virar_byte(b / acervo.CLASSES),
    lambda b: (b / acervo.COMPLEMENTO).unlink(),
    lambda b: (b / "classe-7510-2026.parquet").unlink(),
    lambda b: (b / "extra.txt").write_text("x", encoding="utf-8"),
    lambda b: (b / coletar.INDICE).unlink(),
    lambda b: gravar(b / coletar.INDICE, {**ler(b / coletar.INDICE), "versao": 1}),
    shutil.rmtree,
], ids=["parquet", "complemento", "classes", "sem-complemento", "sem-parquet", "extra", "sem-indice", "formato-antigo", "sem-pasta"])
@pytest.mark.parametrize("comando", ["gerar", "preparar-release"])
def test_base_adulterada_e_recusada_antes_de_qualquer_leitura(base, tmp_path, monkeypatch, capsys, estrago, comando):
    estrago(base)
    for nome in ("carregar_carga", "resumo_da_coleta"):
        monkeypatch.setattr(coletar, nome, lambda pasta: pytest.fail("leu a coleta com uma base inválida"))
    monkeypatch.setattr(acervo, "ler", lambda *a: pytest.fail("leu a base antes de conferir"))
    opcoes = ["--coleta", str(tmp_path / "coleta"), "--sem-cadastro", "--base-release", str(base)]
    if comando == "gerar":
        with pytest.raises(coletar.ReleaseInvalido):
            gerar.main([*opcoes, "--saida", str(tmp_path / "site")])
    else:
        argumentos = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos"), *opcoes]
        assert coletar.main(argumentos) == coletar.SAIDA_ERRO and capsys.readouterr().err
    assert {caminho.name for caminho in tmp_path.iterdir()} <= {"base"}


def _primeiro_sem_nome(conteudo: dict, **campos) -> None:
    conteudo["fornecedores_sem_nome"][0].update(campos)


@pytest.mark.parametrize("estrago", [
    lambda b: _mudar_complemento(b, 1, registro=999),
    lambda b: _mudar_complemento(b, 1, marca_omitida=True),              # diz que omitiu, mas a marca está lá
    lambda b: _mudar_complemento(b, 1, marca_omitida=None),
    lambda b: _mudar_complemento(b, 1, fornecedor_ressalva="FULANA"),
    lambda b: _mudar_complemento(b, 35, fornecedor_ressalva=p.RESSALVA_SEM_NOME_NO_CADASTRO),  # ressalva em quem não tem nome
    lambda b: _mudar_classes(b, lambda c: c.update(versao=2)),
    lambda b: _mudar_classes(b, lambda c: c.update(versao=True)),
    lambda b: _mudar_classes(b, lambda c: c.update(versao=1.0)),
    lambda b: _mudar_classes(b, lambda c: c.pop("retiradas")),
    lambda b: _mudar_classes(b, lambda c: c.update(retiradas="não")),
    lambda b: _mudar_classes(b, lambda c: c.update(classes=[])),
    lambda b: _mudar_classes(b, lambda c: c["classes"].append(c["classes"][0])),
    lambda b: _mudar_classes(b, lambda c: c["classes"][0].update(classe=9999)),
    lambda b: _mudar_classes(b, lambda c: c["classes"][0].update(coleta_fim="ontem")),
    lambda b: _mudar_classes(b, lambda c: c["classes"][0].update(cadastro_do_cnpj="2026-13")),
    lambda b: _mudar_classes(b, lambda c: c["classes"][0].update(cadastro_do_cnpj=None)),      # há nome sem cadastro
    lambda b: _mudar_classes(b, lambda c: c["classes"][0].update(totais_por_pdm={"500": -1})),
    lambda b: _mudar_classes(b, lambda c: c["classes"][0].pop("fonte")),
    lambda b: _mudar_classes(b, lambda c: c["fornecedores_sem_nome"].pop()),
    lambda b: _mudar_classes(b, lambda c: c["fornecedores_sem_nome"].append(c["fornecedores_sem_nome"][0])),
    lambda b: _mudar_classes(b, lambda c: _primeiro_sem_nome(c, fornecedores=0)),
    lambda b: _mudar_classes(b, lambda c: _primeiro_sem_nome(c, fornecedores=1000)),           # mais fornecedores que preços
    lambda b: _mudar_classes(b, lambda c: _primeiro_sem_nome(c, fornecedores=True)),
    lambda b: _mudar_classes(b, lambda c: _primeiro_sem_nome(c, unidade="KG")),
    lambda b: _mudar_classes(b, lambda c: _primeiro_sem_nome(c, documento="1")),
])
def test_verificacao_confere_o_complemento_e_nao_so_o_hash(base, estrago):
    _refazer_indices(base)
    coletar.verificar_release(base)
    estrago(base)
    _refazer_indices(base)
    with pytest.raises(coletar.ReleaseInvalido, match="acervo-") as erro:
        coletar.verificar_release(base)
    assert "FULANA" not in str(erro.value)


def test_verificacao_acha_documento_no_complemento(base):
    _mudar_complemento(base, 1, nome_da_unidade_compradora=ficticio.CPF)
    _refazer_indices(base)
    with pytest.raises(exportar.DadoPessoalNaSaida, match=acervo.COMPLEMENTO) as erro:
        coletar.verificar_release(base)
    assert ficticio.CPF not in str(erro.value)


def test_release_recusa_site_gerado_com_outra_base_ou_sem_ela(tmp_path, so_a, a_mais_b):
    da_coleta = carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12")
    outra = publicar(tmp_path / "outra", carga(NOVOS_DE_A, A), cadastro())
    for i, errada in enumerate((gerar.tratar(*da_coleta), gerar.tratar(*da_coleta, coletar.carregar_base(outra.anexos)))):
        with pytest.raises((coletar.ReleaseInvalido, exportar.ConciliacaoAberta)):
            coletar.preparar_release(a_mais_b.site, tmp_path / f"anexos{i}", errada)
        assert not (tmp_path / f"anexos{i}").exists()


def test_release_recusa_cadastro_de_outro_mes_quando_ha_classe_sem_cadastro(tmp_path, capsys, monkeypatch):
    """Com uma classe feita sem cadastro na base, o campo do mês único fica vazio com qualquer mês."""
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A), fornecedores.SEM_CADASTRO)
    rodar(tmp_path / "coleta", Fonte(REGISTROS_DE_B), classes=[B])
    da_coleta = ["--coleta", str(tmp_path / "coleta"), "--base-release", str(base.anexos)]
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda *_: cadastro("2026-11"))
    assert gerar.main([*da_coleta, "--saida", str(tmp_path / "site")]) == 0
    manifesto = ler(tmp_path / "site" / "dados" / "manifesto.json")
    assert (manifesto["cadastro_do_cnpj"], manifesto["cadastros_do_cnpj"]) == (None, ["2026-11"])
    preparar = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos"), *da_coleta]
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda *_: cadastro("2026-12"))
    assert coletar.main(preparar) == coletar.SAIDA_ERRO and "outro cadastro" in capsys.readouterr().err
    assert coletar.main([*preparar, "--sem-cadastro"]) == coletar.SAIDA_ERRO and "outro cadastro" in capsys.readouterr().err
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda *_: cadastro("2026-11"))
    assert coletar.main(preparar) == 0


def test_release_recusa_faltar_a_base_mesmo_sem_nenhuma_classe_mantida(tmp_path, capsys):
    """Com todas as classes coletadas de novo, só o campo da versão anterior diz que houve uma base."""
    rodar(tmp_path / "coleta", Fonte(), classes=[A])
    da_coleta = ["--coleta", str(tmp_path / "coleta"), "--sem-cadastro"]
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A), fornecedores.SEM_CADASTRO)
    com_base = [*da_coleta, "--base-release", str(base.anexos)]
    assert gerar.main([*com_base, "--saida", str(tmp_path / "site")]) == 0
    preparar = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos")]
    assert coletar.main([*preparar, *da_coleta]) == coletar.SAIDA_ERRO and "outra versão anterior" in capsys.readouterr().err
    assert coletar.main([*preparar, *com_base]) == 0


def test_teto_do_site_conta_as_classes_mantidas(tmp_path, so_a, so_b):
    teto = so_b.medidas["bytes_do_site"] + 1000
    with pytest.raises(exportar.SiteGrandeDemais):
        gerar.gerar(carga(REGISTROS_DE_B, B), cadastro(), tmp_path / "site", teto, anterior=coletar.carregar_base(so_a.anexos))
    assert list(tmp_path.iterdir()) == []


def test_conciliacao_nao_fecha_se_a_parte_mantida_muda(tmp_path, so_a):
    tratados = gerar.tratar(carga(REGISTROS_DE_B, B), cadastro(), coletar.carregar_base(so_a.anexos))
    next(linha for linha in tratados.linhas if linha["registro"] == 1)["preco"] = 11.01
    with pytest.raises(exportar.ConciliacaoAberta, match="500"):
        exportar.gravar_dados(tratados, tmp_path / "site", tmp_path / "fichas")


# ---------- linha de comando ----------

def test_comandos_acumulam_da_coleta_por_classe_a_versao(tmp_path, capsys):
    """Duas rodadas pela linha de comando, com a coleta por classe, como o fluxo de publicação faz."""
    fonte = Fonte()
    for nome, classe in (("1", A), ("2", B)):
        rodar(tmp_path / f"coleta{nome}", fonte, classes=[classe])
        da_rodada = ["--coleta", str(tmp_path / f"coleta{nome}"), "--sem-cadastro",
                     *(["--base-release", str(tmp_path / "anexos1")] if nome == "2" else [])]
        assert gerar.main([*da_rodada, "--saida", str(tmp_path / f"site{nome}")]) == 0
        preparar = ["preparar-release", "--site", str(tmp_path / f"site{nome}"), "--destino", str(tmp_path / f"anexos{nome}")]
        assert coletar.main([*preparar, *da_rodada]) == 0
        assert coletar.main(["verificar-release", str(tmp_path / f"anexos{nome}")]) == 0
    capsys.readouterr()
    assert set(linhas_de(tmp_path / "anexos2")) == {r["idItemCompra"] for r in ficticio.registros()}
    assert segredos_em(tmp_path / "site2") == segredos_em(tmp_path / "anexos2") == []
    # Sem a mesma base da geração, a versão não é preparada.
    argumentos = ["preparar-release", "--site", str(tmp_path / "site2"), "--destino", str(tmp_path / "anexos3"),
                  "--coleta", str(tmp_path / "coleta2"), "--sem-cadastro"]
    assert coletar.main(argumentos) == coletar.SAIDA_ERRO and "outra versão anterior" in capsys.readouterr().err
    assert not (tmp_path / "anexos3").exists()


VAZIAS = {
    "sem-registro": lambda: Fonte(registros=[]),
    "sem-pdm-ativo": lambda: Fonte(materiais=[{**material, "statusPdm": False} for material in MATERIAIS]),
    "fora-do-catalogo": lambda: Fonte(materiais=[])}


@pytest.mark.parametrize("fonte", VAZIAS.values(), ids=VAZIAS)
def test_comandos_tiram_a_classe_que_voltou_vazia_e_mantem_a_outra(tmp_path, a_mais_b, fonte):
    rodar(tmp_path / "coleta", fonte(), classes=[B])
    da_rodada = ["--coleta", str(tmp_path / "coleta"), "--sem-cadastro", "--base-release", str(a_mais_b.anexos)]
    assert gerar.main([*da_rodada, "--saida", str(tmp_path / "site")]) == 0
    preparar = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos"), *da_rodada]
    assert coletar.main(preparar) == 0 and coletar.main(["verificar-release", str(tmp_path / "anexos")]) == 0
    assert set(linhas_de(tmp_path / "anexos")) == {r["idItemCompra"] for r in REGISTROS_DE_A}
    assert (tmp_path / "site/material/500.html").exists() and not (tmp_path / "site/material/600.html").exists()
    nova = ler(tmp_path / "site/dados/novidades.json")["entradas"][0]
    assert ([c["classe"] for c in nova["classes_que_sairam"]], nova["classes_mantidas"]) == ([B], [A])
    assert nova["atualizado_em"] == coletar.resumo_da_coleta(tmp_path / "coleta")["coleta_fim"]
    assert set(coletar.carregar_base(tmp_path / "anexos").origens) == {A}  # e a versão serve de base para a seguinte


@pytest.mark.parametrize("fonte", VAZIAS.values(), ids=VAZIAS)
def test_coleta_vazia_nao_esvazia_o_acervo(tmp_path, so_a, fonte, capsys):
    """A única classe da base voltou vazia: não sobra o que publicar, e o site anterior fica como estava."""
    rodar(tmp_path / "coleta", fonte(), classes=[A])
    da_rodada = ["--coleta", str(tmp_path / "coleta"), "--sem-cadastro", "--base-release", str(so_a.anexos)]
    anterior = Path(shutil.copytree(so_a.site, tmp_path / "site"))
    antes = dados(anterior)
    with pytest.raises(acervo.AcumuloInvalido, match="ficaria vazio"):
        gerar.main([*da_rodada, "--saida", str(anterior)])
    assert dados(anterior) == antes
    preparar = ["preparar-release", "--site", str(anterior), "--destino", str(tmp_path / "anexos"), *da_rodada]
    assert coletar.main(preparar) == coletar.SAIDA_ERRO and "ficaria vazio" in capsys.readouterr().err
    assert {caminho.name for caminho in tmp_path.iterdir()} == {"coleta", "site"}


@pytest.mark.parametrize("fonte", VAZIAS.values(), ids=VAZIAS)
def test_coleta_vazia_sem_versao_anterior_continua_recusada(tmp_path, fonte, capsys):
    rodar(tmp_path / "coleta", fonte(), classes=[B])
    da_rodada = ["--coleta", str(tmp_path / "coleta"), "--sem-cadastro"]
    with pytest.raises(coletar.ColetaIncompleta, match="nenhum registro"):
        gerar.main([*da_rodada, "--saida", str(tmp_path / "site")])
    preparar = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos"), *da_rodada]
    assert coletar.main(preparar) == coletar.SAIDA_ERRO and "nenhum registro" in capsys.readouterr().err
    assert {caminho.name for caminho in tmp_path.iterdir()} == {"coleta"}


def test_coleta_diz_quais_classes_foram_pedidas_inteiras(tmp_path):
    rodar(tmp_path / "c", Fonte(), classes=[A], pdms=[600])
    assert coletar.carregar_carga(tmp_path / "c").classes == {A}


def test_marcas_da_regra_sao_refeitas_com_os_mesmos_valores(so_a):
    linhas = {linha["registro"]: linha for linha in coletar.carregar_base(so_a.anexos).linhas}
    for chave, publicada in linhas_de(so_a.anexos).items():
        assert {coluna: linhas[chave][coluna] for coluna in precos.COLUNAS if coluna != "data"} == {
            coluna: publicada[coluna] for coluna in precos.COLUNAS if coluna != "data"}
    assert linhas[50]["motivo_da_unidade"] == precos.PECA
