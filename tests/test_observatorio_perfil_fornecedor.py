"""Páginas dos fornecedores que aparecem com nome: quem entra, quem nunca entra, contas, links e segurança. Registros fictícios, sem rede."""
import json
import re
import socket
from collections import Counter
from pathlib import Path

import pytest

from investigacao import privacidade as p
from investigacao.m09_prova_de_conceito import DOMINIO_DA_COMPRA
from observatorio import coletar, exportar, fornecedores, gerar, precos, site
from observatorio import perfil_fornecedor as perfil
from observatorio.retiradas import Retiradas
from tests import ficticio
from tests.ficticio import DISTRIBUIDORA, HOSTIL, INDUSTRIA, registro
from tests.test_observatorio_acervo import A, B, REGISTROS_DE_A, REGISTROS_DE_B, cadastro, carga, publicar, segredos_em
from tests.test_observatorio_anp_no_site import compra as de_combustivel
from tests.test_observatorio_anp_no_site import serie as serie_da_anp
from tests.test_observatorio_ipca import serie as serie_do_ipca
from tests.test_observatorio_nomes_nulos import enderecos_ao_digitar
from tests.test_observatorio_site import FIM_DA_CELULA, Leitor

DA_INDUSTRIA = {"niFornecedor": INDUSTRIA, "nomeFornecedor": "INDUSTRIA EXEMPLO S/A"}
DO_MEI = {"niFornecedor": ficticio.MEI, "nomeFornecedor": f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}"}


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


# ---------- fábricas ----------

def vendas(primeira: int, valores, uasg: str = "100001", **campos) -> list[dict]:
    """Um registro por preço, todos da distribuidora, para o mesmo órgão."""
    return [registro(primeira + n, **{"precoUnitario": valor, "codigoUasg": uasg, "nomeUasg": f"UNIDADE {uasg}", **campos})
            for n, valor in enumerate(valores)]


def tratadas(registros: list[dict], do_mes=None, pedidos=None) -> tuple[list[dict], fornecedores.Fornecedores]:
    juncao = precos.juntar([registros])["registros"]
    linhas = precos.tratar(juncao)
    return linhas, fornecedores.aplicar(linhas, juncao, do_mes or cadastro(), *([pedidos] if pedidos else []))


def calcular(registros: list[dict], com_pagina=(), serie=None) -> tuple[dict, dict]:
    linhas, quem = tratadas(registros)
    return perfil.calcular(linhas, com_pagina, Counter(publico["classe"] for publico in quem.publicos), serie)


def indice_de(rodada) -> dict:
    return json.loads((rodada.site / "dados" / "fornecedores.json").read_text(encoding="utf-8"))


def arquivo_de(rodada, documento: str = DISTRIBUIDORA) -> dict:
    return json.loads((rodada.site / "dados" / "fornecedor" / f"{documento}.json").read_text(encoding="utf-8"))


def html(rodada, nome: str) -> str:
    return " ".join((rodada.site / nome).read_text(encoding="utf-8").split())


def pagina_de(rodada, documento: str = DISTRIBUIDORA) -> str:
    return html(rodada, f"fornecedor/{documento}.html")


def quem_tem_pagina(rodada) -> set[str]:
    """Os três lugares em que um fornecedor existe têm de ter as mesmas empresas."""
    paginas = {caminho.stem for caminho in (rodada.site / "fornecedor").glob("*")}
    arquivos = {caminho.stem for caminho in (rodada.site / "dados" / "fornecedor").glob("*")}
    assert paginas == arquivos == {f["cnpj"] for f in indice_de(rodada)["fornecedores"]}
    assert paginas == set(re.findall(r'href="fornecedor/([^"]*)\.html"', html(rodada, "fornecedores.html")))
    return paginas


@pytest.fixture(scope="module")
def tudo(tmp_path_factory):
    """As duas classes fictícias, com todas as classes de fornecedor, texto hostil e as duas marcas."""
    return publicar(tmp_path_factory.mktemp("tudo"), carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), cadastro())


# ---------- quem entra e quem nunca entra ----------

def test_so_pessoa_juridica_confirmada_tem_pagina(tudo):
    assert quem_tem_pagina(tudo) == {DISTRIBUIDORA, INDUSTRIA, HOSTIL}
    assert segredos_em(tudo.site) == [] and tudo.medidas["fornecedores_com_pagina"] == 3


@pytest.mark.parametrize("classe", p.MASCARADOS)
def test_classe_sem_nome_nunca_entra_mesmo_com_documento_na_linha(classe):
    """A linha não deveria trazer CNPJ nem nome. Se trouxer, por um erro antes daqui, eles não passam."""
    linhas, _ = tratadas(vendas(1, [10.0, 11.0]) + vendas(10, [12.0], **DA_INDUSTRIA))
    for linha in linhas:
        if linha["fornecedor_documento"] == DISTRIBUIDORA:
            linha["fornecedor_classe"] = classe
    indice, resumos = perfil.calcular(linhas, (), {classe: 1})
    assert list(resumos) == [INDUSTRIA] and [f["cnpj"] for f in indice["fornecedores"]] == [INDUSTRIA]
    assert indice["sem_nome"] == [{"classe": classe, "registros": 2, "fornecedores": 1}]
    assert "DISTRIBUIDORA" not in json.dumps([indice, resumos]) and DISTRIBUIDORA not in json.dumps([indice, resumos])


@pytest.mark.parametrize("classe", [None, "", "PESSOA JURÍDICA", "pessoa_juridica", "outra"])
def test_classe_desconhecida_para_a_geracao(classe):
    linhas, _ = tratadas(vendas(1, [10.0]))
    linhas[0]["fornecedor_classe"] = classe
    with pytest.raises(perfil.PerfilInvalido, match="classe de fornecedor desconhecida"):
        perfil.calcular(linhas, (), {})


@pytest.mark.parametrize("campos", [
    {"fornecedor_documento": None}, {"fornecedor_documento": ficticio.CPF}, {"fornecedor_documento": DISTRIBUIDORA[:12] + "99"},
    {"fornecedor_documento": "../" + DISTRIBUIDORA[3:]}, {"fornecedor_documento": DISTRIBUIDORA + "\n"},
    {"fornecedor_documento": DISTRIBUIDORA + " "}, {"fornecedor_documento": "33.444.555/0001-81"},
    {"fornecedor_documento": "0" * 14}, {"fornecedor_nome": None}, {"fornecedor_nome": " "}])
def test_pessoa_juridica_sem_cnpj_ou_sem_nome_para_a_geracao(campos):
    linhas, _ = tratadas(vendas(1, [10.0]))
    linhas[0].update(campos)
    with pytest.raises(perfil.PerfilInvalido) as erro:
        perfil.calcular(linhas, (), {})
    assert "DISTRIBUIDORA" not in str(erro.value) and ficticio.CPF not in str(erro.value) and "33" not in str(erro.value)


def test_empresa_que_e_de_uma_pessoa_no_cadastro_novo_nao_tem_pagina(tmp_path):
    rodada = publicar(tmp_path, carga(vendas(1, [10.0]) + vendas(10, [12.0], **DA_INDUSTRIA), A), cadastro(_33444555=[1, "2"]))
    assert quem_tem_pagina(rodada) == {INDUSTRIA}
    assert segredos_em(tmp_path, ("DISTRIBUIDORA", DISTRIBUIDORA)) == []


def test_filial_tem_a_propria_pagina_e_cai_junto_com_a_que_e_de_pessoa(tmp_path):
    filial = ficticio.cnpj("334445550002")
    das_duas = vendas(1, [10.0] * 3) + vendas(10, [20.0] * 2, niFornecedor=filial)
    rodada = publicar(tmp_path / "1", carga(das_duas, A), cadastro())
    assert quem_tem_pagina(rodada) == {DISTRIBUIDORA, filial}
    assert [arquivo_de(rodada, quem)["registros"] for quem in (DISTRIBUIDORA, filial)] == [3, 2]
    # A filial aparece numa compra com o nome no formato de firma individual: nenhuma das duas pode ter página.
    das_duas[-1]["nomeFornecedor"] = "33.444.555 FULANA SECRETA DE EXEMPLO"
    outra = publicar(tmp_path / "2", carga(das_duas, A), cadastro())
    assert quem_tem_pagina(outra) == set() and segredos_em(tmp_path / "2", ("SECRETA", "DISTRIBUIDORA", DISTRIBUIDORA, filial)) == []


def test_cnpj_com_letra_vira_endereco(tmp_path):
    com_letra = ficticio.cnpj("22333444AB01")
    rodada = publicar(tmp_path, carga(vendas(1, [10.0], niFornecedor=com_letra, nomeFornecedor="INDUSTRIA EXEMPLO S/A"), A), cadastro())
    assert quem_tem_pagina(rodada) == {com_letra}
    assert f"22.333.444/AB01-{com_letra[12:]}" in pagina_de(rodada, com_letra) and arquivo_de(rodada, com_letra)["cnpj"] == com_letra


# ---------- quem não está na lista ----------

def test_indice_conta_todos_os_registros_e_quem_esta_sem_nome(tudo):
    indice = indice_de(tudo)
    por_classe = {c["classe"]: c["registros"] for c in indice["sem_nome"]}
    assert indice["registros_com_nome"] + indice["registros_sem_nome"] == indice["registros"] == tudo.medidas["registros"]
    assert {p.PESSOA_JURIDICA: indice["registros_com_nome"], **por_classe} == tudo.medidas["registros_por_classe_de_fornecedor"]
    assert {p.PESSOA_JURIDICA: len(indice["fornecedores"]), **{c["classe"]: c["fornecedores"] for c in indice["sem_nome"]}} == \
        tudo.medidas["fornecedores_por_classe"]
    assert set(por_classe) == set(p.MASCARADOS) and sum(f["registros"] for f in indice["fornecedores"]) == indice["registros_com_nome"]
    pagina = html(tudo, "fornecedores.html")
    tabela = pagina[pagina.index("Registros desta carga, pela classe do fornecedor</caption>"):pagina.index("<h2>")]
    linhas = dict(re.findall(r'<th scope="row">(.*?)<td class="num">([0-9.]+)<small>[^<]*%</small>' + FIM_DA_CELULA, tabela))
    assert linhas == {"pessoa jurídica, com nome nesta lista": str(indice["registros_com_nome"]), **{c: str(n) for c, n in por_classe.items()}}
    assert perfil.QUEM_ENTRA in pagina and "esta lista não é a de todos os fornecedores" in pagina


def test_quem_nao_tem_nome_nao_aponta_ninguem(tudo):
    """Das classes sem nome só saem contagens."""
    for classe in indice_de(tudo)["sem_nome"]:
        assert set(classe) == {"classe", "registros", "fornecedores"} and type(classe["registros"]) is type(classe["fornecedores"]) is int


def test_sem_o_cadastro_a_lista_sai_vazia_e_a_pagina_diz_por_que(tmp_path):
    rodada = publicar(tmp_path, carga(REGISTROS_DE_A, A), fornecedores.SEM_CADASTRO)
    indice, pagina = indice_de(rodada), html(rodada, "fornecedores.html")
    assert quem_tem_pagina(rodada) == set() and not (rodada.site / "fornecedor").exists() and not (rodada.site / "dados" / "fornecedor").exists()
    assert (indice["registros_com_nome"], indice["registros_sem_nome"]) == (0, indice["registros"]) and rodada.medidas["fornecedores_com_pagina"] == 0
    assert "foi gerada sem o cadastro do CNPJ" in pagina and "caixa-de-busca" not in pagina and "fornecedores.js" not in pagina
    assert "fornecedor/" not in html(rodada, "material/500.html") and segredos_em(tmp_path, ("DISTRIBUIDORA", DISTRIBUIDORA)) == []


def test_com_o_cadastro_e_sem_ninguem_confirmado_a_nota_e_outra(tmp_path):
    rodada = publicar(tmp_path, carga([registro(1, **DO_MEI)], A), cadastro())
    pagina = html(rodada, "fornecedores.html")
    assert quem_tem_pagina(rodada) == set() and "sem o cadastro do CNPJ" not in pagina and "nenhum fornecedor dela pode aparecer com nome" in pagina


# ---------- retiradas ----------

@pytest.mark.parametrize("com_base", [False, True])
def test_retirada_por_cnpj_tira_a_pagina_e_por_registro_tira_so_a_linha(tmp_path, com_base):
    de_a = vendas(1, [10.0] * 5) + vendas(20, [12.0] * 4, **DA_INDUSTRIA)
    de_b = [{**r, "idItemCompra": r["idItemCompra"] + 500, "codigoClasse": B, "nomeClasse": "OUTRA CLASSE", "codigoPdm": 600,
             "codigoItemCatalogo": 200} for r in de_a]
    pedidos = Retiradas(raizes=frozenset({DISTRIBUIDORA[:8]}), registros=frozenset({20}), pedidos=2)
    if com_base:
        base = publicar(tmp_path / "1", carga(de_a, A), cadastro())
        assert quem_tem_pagina(base) == {DISTRIBUIDORA, INDUSTRIA}
        rodada = publicar(tmp_path / "2", carga(de_b, B), cadastro(), base.anexos, pedidos)
    else:
        rodada = publicar(tmp_path / "2", carga(de_a + de_b, A, B), cadastro(), pedidos=pedidos)
    assert quem_tem_pagina(rodada) == {INDUSTRIA}
    da_industria = arquivo_de(rodada, INDUSTRIA)
    assert da_industria["registros"] == 7 and len(da_industria["compras_recentes"]) == 7
    # A distribuidora e o registro retirado da indústria, que conta à parte para não dizer de quem é.
    assert indice_de(rodada)["sem_nome"] == [{"classe": p.SEM_CONFIRMACAO, "registros": 11, "fornecedores": None if com_base else 2}]
    assert segredos_em(tmp_path / "2", ("DISTRIBUIDORA", DISTRIBUIDORA)) == []


def test_quem_teve_todos_os_registros_retirados_nao_tem_pagina(tmp_path):
    registros = vendas(1, [10.0, 11.0]) + vendas(20, [12.0], **DA_INDUSTRIA)
    rodada = publicar(tmp_path, carga(registros, A), cadastro(), pedidos=Retiradas(registros=frozenset({1, 2}), pedidos=1))
    assert quem_tem_pagina(rodada) == {INDUSTRIA} and segredos_em(tmp_path, ("DISTRIBUIDORA", DISTRIBUIDORA)) == []


def test_um_registro_retirado_conta_como_um_fornecedor_sem_nome(tmp_path):
    rodada = publicar(tmp_path, carga(vendas(1, [10.0, 11.0]), A), cadastro(), pedidos=Retiradas(registros=frozenset({1}), pedidos=1))
    assert quem_tem_pagina(rodada) == {DISTRIBUIDORA} and arquivo_de(rodada)["registros"] == 1
    assert indice_de(rodada)["sem_nome"] == [{"classe": p.SEM_CONFIRMACAO, "registros": 1, "fornecedores": 1}]


# ---------- classes mantidas de uma versão anterior ----------

def test_classe_mantida_da_a_mesma_pagina_de_uma_coleta_so(tmp_path, tudo):
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A), cadastro())
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro(), base.anexos)
    assert quem_tem_pagina(segunda) == quem_tem_pagina(tudo)
    for documento in (DISTRIBUIDORA, INDUSTRIA, HOSTIL):
        assert arquivo_de(segunda, documento) == arquivo_de(tudo, documento) and pagina_de(segunda, documento) == pagina_de(tudo, documento)
    # Na parte mantida, quem está sem nome não tem identificador. Um número que valesse só para a coleta nova enganaria.
    assert {c["fornecedores"] for c in indice_de(segunda)["sem_nome"]} == {None}
    pagina = html(segunda, "fornecedores.html")
    assert "não dá para dizer quantos fornecedores diferentes são" in pagina and pagina.count("não se sabe") == len(p.MASCARADOS)
    assert "não se sabe" not in html(tudo, "fornecedores.html") and segredos_em(tmp_path / "2") == []


def test_base_toda_substituida_volta_a_contar_os_sem_nome(tmp_path):
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_B, B), cadastro())
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro(), base.anexos)
    assert {c["classe"]: c["fornecedores"] for c in indice_de(segunda)["sem_nome"]} == {p.PESSOA_FISICA: 1, p.MEI: 1}


def test_quem_perde_o_nome_no_cadastro_novo_perde_a_pagina(tmp_path):
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A), cadastro())
    segunda = publicar(tmp_path / "2", carga([r for r in REGISTROS_DE_B if r["niFornecedor"] != DISTRIBUIDORA], B),
                       cadastro("2026-12", _33444555=[1, "2"]), base.anexos)
    assert quem_tem_pagina(segunda) == {INDUSTRIA, HOSTIL} and segredos_em(tmp_path / "2", ("DISTRIBUIDORA", DISTRIBUIDORA)) == []


def test_rodada_sem_cadastro_mantem_so_quem_a_base_ja_mostrava(tmp_path):
    base = publicar(tmp_path / "1", carga([r for r in REGISTROS_DE_A if r["niFornecedor"] == INDUSTRIA], A), cadastro())
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), fornecedores.SEM_CADASTRO, base.anexos)
    assert quem_tem_pagina(segunda) == {INDUSTRIA} and "foi gerada sem o cadastro" not in html(segunda, "fornecedores.html")


# ---------- contas ----------

def test_resumo_de_um_fornecedor():
    registros = [
        *vendas(1, [10.0, 12.0, 14.0]), *vendas(10, [20.0], "100002", esfera="E", estado="SP", dataCompra="2024-02-03"),
        *vendas(20, [99.0], criterioJulgamento="D"), *vendas(21, [98.0], criterioJulgamento="0"), *vendas(22, [0.0]),
        *vendas(30, [7.0], codigoPdm=501, nomePdm="ÁGUA", codigoItemCatalogo=101, codigoUasg=None, nomeUasg=None, estado=None, esfera=None,
                dataCompra=None),
        *vendas(40, [30.0, 40.0], **DA_INDUSTRIA)]
    indice, resumos = calcular(registros, com_pagina={"100001"})
    dele = resumos[DISTRIBUIDORA]
    assert (dele["cnpj"], dele["cnpj_formatado"], dele["nome"]) == (DISTRIBUIDORA, "33.444.555/0001-81", "DISTRIBUIDORA MODELO LTDA")
    assert (dele["registros"], dele["precos"], dele["materiais"], dele["codigos"], dele["orgaos"], dele["ufs"]) == (8, 5, 2, 2, 2, 2)
    assert dele["fora_das_estatisticas"] == {"critério não confirmado": 1, "maior desconto": 1, precos.SEM_PRECO: 1}
    assert dele["periodo"][0] == "2024-02-03" and dele["registros_sem_comprador"] == 1
    assert dele["por_uf"] == [{"uf": "PA", "registros": 6}, {"uf": "SP", "registros": 1}, {"uf": None, "registros": 1}]
    assert dele["por_esfera"] == [{"esfera": "F", "registros": 6}, {"esfera": "E", "registros": 1}, {"esfera": None, "registros": 1}]
    assert dele["compradores"] == [
        {"uasg": "100001", "nome": "UNIDADE 100001", "esfera": "F", "uf": "PA", "registros": 6, "pagina": True},
        {"uasg": "100002", "nome": "UNIDADE 100002", "esfera": "E", "uf": "SP", "registros": 1, "pagina": False}]
    agua, exemplo = dele["itens"]
    assert (agua["material"], agua["do_fornecedor"]) == ("ÁGUA", {"precos": 1, "mediana": 7.0, "periodo": None})
    assert exemplo["registros"] == 7 and exemplo["do_fornecedor"] == {"precos": 4, "mediana": 13.0, "periodo": ["2024-02-03", "2026-04-15"]}
    # 10, 12, 14, 20, 30 e 40: os dele e os da outra.
    assert exemplo["de_todos"] == {"precos": 6, "mediana": 17.0, "periodo": ["2024-02-03", "2026-06-15"]}
    assert indice["fornecedores"][0] == {campo: dele[campo] for campo in (
        "cnpj", "cnpj_formatado", "nome", "registros", "precos", "materiais", "orgaos", "ufs", "periodo")}


def test_mediana_de_todos_e_a_da_pagina_do_material(tudo):
    """Os dois números têm de ser o mesmo em qualquer lugar do site."""
    conferidos = 0
    for documento in (DISTRIBUIDORA, INDUSTRIA, HOSTIL):
        for item in arquivo_de(tudo, documento)["itens"]:
            material = json.loads((tudo.site / "dados" / "pdm" / f'{item["pdm"]}.json').read_text(encoding="utf-8"))
            grupo, = [u for c in material["codigos"] if c["codigo"] == item["codigo"] for u in c["unidades"] if u["unidade"] == item["unidade"]]
            assert {campo: item["de_todos"][campo] for campo in ("precos", "mediana")} == {
                campo: grupo["resumo"][campo] for campo in ("precos", "mediana")}
            conferidos += 1
    assert conferidos == 4


def test_fornecedor_sozinho_no_grupo_e_dito(tmp_path):
    rodada = publicar(tmp_path, carga(vendas(1, [10.0, 20.0]), A), cadastro())
    pagina = pagina_de(rodada)
    assert "2 preços, 2026, todos deste fornecedor" in pagina and pagina.count("R$ 15,00") == 2


def test_anos_da_mediana_sao_os_dos_precos_que_entram_nela(tmp_path):
    """O registro por maior desconto é de 2023 e não entra na conta: a mediana não pode dizer que é de 2023."""
    registros = vendas(1, [70.0], criterioJulgamento="D", dataCompra="2023-05-10") + vendas(2, [50.0], dataCompra="2026-11-10")
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    dele = arquivo_de(rodada)
    assert dele["itens"][0]["do_fornecedor"]["periodo"] == ["2026-11-10", "2026-11-10"] and dele["periodo"] == ["2023-05-10", "2026-11-10"]
    assert "R$ 50,00<small>1 preço, 2026</small>" in pagina_de(rodada) and "2023 a 2026" not in pagina_de(rodada)


def test_esfera_desconhecida_nao_se_mistura_com_a_nao_informada(tmp_path):
    registros = vendas(1, [10.0], esfera="O") + vendas(2, [10.0], "100002", esfera=None) + vendas(3, [10.0], "100003", esfera="M")
    pagina = pagina_de(publicar(tmp_path, carga(registros, A), cadastro()))
    tabela = pagina[pagina.index("Esfera do órgão que comprou</caption>"):pagina.index("<h2>Compras recentes</h2>")]
    assert re.findall(r'<th scope="row">(.*?)' + FIM_DA_CELULA, tabela) == ["Municipal", "O", "não informada"]
    for uasg, esfera in (("100001", "O"), ("100002", "não informada")):
        assert re.search(f"<small>{uasg}</small><td>{esfera}{FIM_DA_CELULA}", pagina)


def test_sem_unidade_nao_ha_mediana_de_todos(tmp_path):
    campos = {"siglaUnidadeFornecimento": None, "capacidadeUnidadeFornecimento": 0.0, "siglaUnidadeMedida": None}
    rodada = publicar(tmp_path, carga(vendas(1, [10.0, 20.0], **campos) + vendas(10, [500.0], **{**DA_INDUSTRIA, **campos}), A), cadastro())
    item, = arquivo_de(rodada)["itens"]
    assert (item["unidade_informada"], item["de_todos"], item["do_fornecedor"]["mediana"]) == (False, None, 15.0)
    assert "<small>não comparada: a unidade não está completa</small>" in pagina_de(rodada)


def test_so_maior_desconto_nao_tem_mediana_nenhuma(tmp_path):
    rodada = publicar(tmp_path, carga(vendas(1, [10.0], criterioJulgamento="D") + vendas(10, [12.0], **DA_INDUSTRIA), A), cadastro())
    item, = arquivo_de(rodada)["itens"]
    assert item["do_fornecedor"] is None and item["de_todos"] is None
    pagina = pagina_de(rodada)
    assert "sem preço comparável" in pagina and "Fora das contas acima: 1 com maior desconto" in pagina


def test_marcas_dos_precos_aparecem_com_o_selo(tudo):
    pagina = pagina_de(tudo)
    item = next(i for i in arquivo_de(tudo)["itens"] if i["codigo"] == 100)
    assert (item["valores_atipicos"], item["unidades_a_conferir"]) == (3, 2)
    assert '#valor-atipico">3 valores atípicos</a>' in pagina and '#unidade-a-conferir">2 unidades a conferir</a>' in pagina


def test_nome_e_ressalva_sao_os_da_mesma_compra():
    linhas, _ = tratadas(vendas(1, [10.0], dataCompra="2024-01-01") + vendas(2, [10.0], dataCompra="2026-01-01"))
    antiga, nova = linhas
    antiga.update(fornecedor_nome="NOME ANTIGO LTDA", fornecedor_ressalva=p.RESSALVA_SEM_NOME_NO_CADASTRO)
    nova.update(fornecedor_nome="NOME NOVO LTDA", fornecedor_ressalva=None)
    dele = perfil.calcular(linhas, (), {})[1][DISTRIBUIDORA]
    assert (dele["nome"], dele["ressalva"]) == ("NOME NOVO LTDA", None)
    nova["fornecedor_ressalva"] = p.RESSALVA_SEM_NOME_NO_CADASTRO
    assert perfil.calcular(linhas, (), {})[1][DISTRIBUIDORA]["ressalva"] == p.RESSALVA_SEM_NOME_NO_CADASTRO


# ---------- IPCA e ANP ----------

def test_ipca_acrescenta_a_corrigida_sem_mexer_na_da_epoca(tmp_path):
    registros = [*vendas(1, [100.0], dataCompra="2024-11-10"), *vendas(2, [100.0], dataCompra="2026-12-10"),
                 *vendas(10, [50.0], dataCompra="2026-11-10", **DA_INDUSTRIA)]
    serie = serie_do_ipca()
    for nome, da_vez in (("sem", None), ("com", serie)):
        gerar.gerar(carga(registros, A), cadastro(), tmp_path / nome, serie=da_vez)
    sem, com = (json.loads((tmp_path / nome / "dados" / "fornecedor" / f"{DISTRIBUIDORA}.json").read_text(encoding="utf-8"))["itens"][0]
                for nome in ("sem", "com"))
    for lado in ("do_fornecedor", "de_todos"):
        assert {campo: com[lado][campo] for campo in sem[lado]} == sem[lado] and "mediana_corrigida" not in sem[lado]
    corrigido = round(serie.corrigir(100.0, "2024-11-10"), 6)
    assert com["do_fornecedor"] == {"precos": 2, "mediana": 100.0, "periodo": ["2024-11-10", "2026-12-10"], "mediana_corrigida": corrigido,
                                    "sem_correcao": 1} and corrigido != 100.0
    pagina = " ".join((tmp_path / "com" / "fornecedor" / f"{DISTRIBUIDORA}.html").read_text(encoding="utf-8").split())
    assert "R$ 100,00" in pagina
    # A compra de dezembro não tem índice: a mediana corrigida é de menos preços que a da época, e a tabela diz de quantos.
    assert f"{site.preco(corrigido)} corrigida, de 1 dos 2 preços" in pagina and "corrigida, de 2 dos 3 preços" in pagina
    assert 'metodologia.html#ipca">corrigidos pelo IPCA</a> para 11/2026' in pagina
    assert "sem correção pela inflação" in (tmp_path / "sem" / "fornecedor" / f"{DISTRIBUIDORA}.html").read_text(encoding="utf-8")


def test_preco_que_nao_tem_correcao_diz_isso(tmp_path):
    gerar.gerar(carga(vendas(1, [100.0], dataCompra="2026-12-10"), A), cadastro(), tmp_path / "s", serie=serie_do_ipca())
    pagina = (tmp_path / "s" / "fornecedor" / f"{DISTRIBUIDORA}.html").read_text(encoding="utf-8")
    assert pagina.count("sem correção pelo IPCA") == 2


def test_anp_nao_muda_nada_nos_fornecedores(tmp_path):
    registros = [de_combustivel(n, precoUnitario=6.0 + n / 10) for n in range(1, 8)]
    for nome, anp in (("sem", None), ("com", serie_da_anp())):
        gerar.gerar(exportar.Carga([registros], "2026-12-20T04:06:22Z", "2026-12-20T04:14:12Z"), cadastro(), tmp_path / nome, anp=anp)
    assert b"Refer" in (tmp_path / "com" / "material" / "19737.html").read_bytes()
    for nome in ("dados/fornecedores.json", f"dados/fornecedor/{DISTRIBUIDORA}.json", "fornecedores.html", f"fornecedor/{DISTRIBUIDORA}.html"):
        assert (tmp_path / "sem" / nome).read_bytes() == (tmp_path / "com" / nome).read_bytes()


# ---------- ordem e enquadramento ----------

def test_listas_seguem_o_alfabeto_e_nunca_o_tamanho_nem_o_preco(tmp_path):
    outra = ficticio.cnpj("778889990001")
    registros = [*vendas(1, [900.0]), *vendas(10, [1.0] * 9, "100009", **DA_INDUSTRIA),
                 *vendas(30, [5.0] * 4, "100005", niFornecedor=outra, nomeFornecedor="Água S.A."),
                 *vendas(50, [2.0] * 3, "100009", codigoPdm=501, nomePdm="ZINCO", codigoItemCatalogo=101),
                 *vendas(60, [3.0], "100002", codigoPdm=502, nomePdm="areia", codigoItemCatalogo=102)]
    for r in registros:
        r["nomeUasg"] = {"100001": "ZELO", "100009": "Água Limpa", "100002": "MEIO", "100005": "OUTRA"}[r["codigoUasg"]]
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert [f["nome"] for f in indice_de(rodada)["fornecedores"]] == ["Água S.A.", "DISTRIBUIDORA MODELO LTDA", "INDUSTRIA EXEMPLO S/A"]
    dele = arquivo_de(rodada)
    assert [i["material"] for i in dele["itens"]] == ["areia", "MATERIAL DE EXEMPLO", "ZINCO"]
    assert [c["nome"] for c in dele["compradores"]] == ["Água Limpa", "MEIO", "ZELO"]
    assert re.findall(r'<a href="fornecedor/[^"]*">(.*?)</a>', html(rodada, "fornecedores.html")) == [
        f["nome"] for f in indice_de(rodada)["fornecedores"]]


def test_lista_longa_e_cortada_na_pagina_e_inteira_no_arquivo(tmp_path, monkeypatch):
    registros = [r for n, (nome, quantos) in enumerate((("ZINCO", 3), ("AREIA", 1), ("MADEIRA", 2)))
                 for r in vendas(100 * n + 1, [10.0] * quantos, f"10000{n}", codigoPdm=501 + n, nomePdm=nome, codigoItemCatalogo=101 + n)]
    monkeypatch.setattr(site, "ITENS_NA_PAGINA", 2)
    monkeypatch.setattr(site, "COMPRADORES_NA_PAGINA", 1)
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    pagina = pagina_de(rodada)
    tabela = pagina[pagina.index("2 com mais registros, de 3, em ordem alfabética; o arquivo traz todos</caption>"):]
    assert re.findall(r'<a href="../material/[0-9]+\.html#[^"]*">(.*?)</a>', tabela[:tabela.index("</table>")]) == ["MADEIRA", "ZINCO"]
    assert "1 com mais registros, de 3, em ordem alfabética" in pagina and "UNIDADE 100000" in pagina
    assert (len(arquivo_de(rodada)["itens"]), len(arquivo_de(rodada)["compradores"])) == (3, 3)


JUIZO = re.compile(r"\b(?:ranking|melhor(?:es)?|pior(?:es)?|líder(?:es)?|vencedor\w*|ganhador\w*|campe\w+|top [0-9]+|"
                   r"maiores fornecedores|car[oa]s?|barat[oa]s?|vantaj\w+|econom\w+|exagerad\w+|abusiv\w+)\b", re.I)


def test_nenhuma_palavra_de_ordem_ou_juizo(tudo):
    metodologia = html(tudo, "metodologia.html")
    secao = metodologia[metodologia.index('id="paginas-de-fornecedor"'):metodologia.index('id="reportar"')]
    fontes = [Path(perfil.__file__).read_text(encoding="utf-8"), (site.ESTATICOS / "fornecedores.js").read_text(encoding="utf-8")]
    for texto in (html(tudo, "fornecedores.html"), pagina_de(tudo), secao, *fontes):
        assert not JUIZO.search(texto), JUIZO.search(texto)
    assert "não calcula razão, posição nem nota de fornecedor" in secao and perfil.QUEM_ENTRA in secao
    assert not {"razao", "posicao", "nota", "valor", "valor_total"} & set(arquivo_de(tudo)) and perfil.O_QUE_MOSTRA in pagina_de(tudo)


def test_sancao_e_concentracao_ficam_fora(tudo):
    for nome in ("fornecedores.html", f"fornecedor/{DISTRIBUIDORA}.html", "dados/fornecedores.json", f"dados/fornecedor/{DISTRIBUIDORA}.json"):
        assert not re.search(r"\bCEIS\b|\bCNEP\b|sanç|concentraç|parcela dos", (tudo.site / nome).read_text(encoding="utf-8"), re.I)


# ---------- links ----------

def test_tabelas_de_fornecedores_levam_a_pagina_so_de_quem_tem_nome(tmp_path):
    registros = vendas(1, [10.0] * 20) + vendas(30, [11.0] * 2, **DA_INDUSTRIA) + vendas(40, [12.0] * 3, **DO_MEI) \
        + vendas(50, [12.0], niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["pf"])
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    for nome, comeco, fim in (("material/500.html", "<h4>Quem fornece</h4>", "<h4>Por estado</h4>"),
                              ("orgao/100001.html", "<h2>De quem comprou</h2>", "<h2>Qualidade")):
        pagina = html(rodada, nome)
        parte = pagina[pagina.index(comeco):pagina.index(fim)]
        assert re.findall(r'<a href="../fornecedor/(\w+)\.html">CNPJ (.*?)</a>', parte) == [
            (DISTRIBUIDORA, site.cnpj(DISTRIBUIDORA)), (INDUSTRIA, site.cnpj(INDUSTRIA))]
        for classe in (p.MEI, p.PESSOA_FISICA):
            assert re.search(rf'<th scope="row">{classe}(?: \(1\))?{FIM_DA_CELULA}', parte)


def test_todo_link_das_paginas_existe_ate_o_trecho(tudo):
    vistos = 0
    for nome in ("fornecedores.html", *(f"fornecedor/{documento}.html" for documento in (DISTRIBUIDORA, INDUSTRIA, HOSTIL))):
        for a in Leitor((tudo.site / nome).read_text(encoding="utf-8")).de("a"):
            if a["href"].startswith("https://"):
                assert a["href"].startswith(f"https://{DOMINIO_DA_COMPRA}/") and a["rel"] == "noopener noreferrer"
                continue
            arquivo, _, parte = a["href"].partition("#")
            alvo = ((tudo.site / nome).parent / arquivo).resolve() if arquivo else tudo.site / nome
            assert alvo.is_file() and (not parte or f'id="{parte}"' in alvo.read_text(encoding="utf-8")), (nome, a["href"])
            vistos += 1
    assert vistos > 50


def test_orgao_sem_pagina_aparece_sem_link(tmp_path):
    registros = vendas(1, [10.0] * 20, "100001") + vendas(30, [10.0], "100002") + vendas(40, [10.0] * 20, "10-3")
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    pagina = pagina_de(rodada)
    assert '<a href="../orgao/100001.html">UNIDADE 100001</a><small>100001</small>' in pagina
    for uasg in ("100002", "10-3"):
        assert re.search(f'<th scope="row">UNIDADE {uasg}<small>{uasg}</small>{FIM_DA_CELULA}', pagina)
    assert not (rodada.site / "orgao" / "100002.html").exists()


def test_compras_recentes_levam_ao_registro_original(tudo):
    dele = arquivo_de(tudo)
    assert len(dele["compras_recentes"]) == exportar.COMPRAS_RECENTES < dele["registros"]
    assert not any("fornecedor" in compra for compra in dele["compras_recentes"])
    pagina = pagina_de(tudo)
    tabela = pagina[pagina.index("<h2>Compras recentes</h2>"):]
    assert f'As 20 mais recentes de {dele["registros"]}' in tabela and tabela.count(f"https://{DOMINIO_DA_COMPRA}/") == 20


@pytest.mark.parametrize("link", ["javascript:alert(1)", "https://exemplo.com/?compra=07001405900422025",
                                  f'https://{DOMINIO_DA_COMPRA}/"onclick="x', None])
def test_link_adulterado_nao_chega_a_pagina(tudo, link):
    dele = arquivo_de(tudo, INDUSTRIA)
    for compra in dele["compras_recentes"]:
        compra["link"] = link
    conteudo = site.pagina_do_fornecedor(dele)
    assert conteudo.count("sem link") == len(dele["compras_recentes"])
    assert not [a for a in Leitor(conteudo).de("a") if re.match(r"[a-z]+:|//", a["href"])]


def test_menu_de_todas_as_paginas_leva_aos_fornecedores(tudo):
    for caminho in tudo.site.rglob("*.html"):
        raiz = "../" if caminho.parent != tudo.site else ""
        atual = ' aria-current="page"' if caminho.name == "fornecedores.html" else ""
        assert f'<a href="{raiz}fornecedores.html"{atual}>Fornecedores</a>' in caminho.read_text(encoding="utf-8"), caminho.name


@pytest.mark.parametrize("cnpj", ["../../x", ficticio.CPF, DISTRIBUIDORA[:12] + "99", ""])
def test_indice_adulterado_nao_vira_caminho(tmp_path, cnpj):
    gerar.gerar(carga(vendas(1, [10.0]), A), cadastro(), tmp_path / "s")
    caminho = tmp_path / "s" / "dados" / "fornecedores.json"
    indice = json.loads(caminho.read_text(encoding="utf-8"))
    indice["fornecedores"][0]["cnpj"] = cnpj
    caminho.write_text(json.dumps(indice), encoding="utf-8")
    with pytest.raises(ValueError, match="sem CNPJ válido"):
        site.gerar_site(tmp_path / "s")


# ---------- segurança ----------

def test_texto_hostil_chega_escapado(tmp_path):
    registros = vendas(1, [10.0] * 3, niFornecedor=HOSTIL, nomeFornecedor=f"FABRICA {ficticio.ATAQUE} S.A.", nomePdm=ficticio.ATAQUE,
                       municipio=ficticio.ATAQUE_EM_ATRIBUTO, marca=f"X {ficticio.ATAQUE}", siglaUnidadeFornecimento=ficticio.ATAQUE_EM_ATRIBUTO)
    for r in registros:
        r["nomeUasg"] = f"HOSPITAL {ficticio.ATAQUE_EM_ATRIBUTO}"
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    for nome in ("fornecedores.html", f"fornecedor/{HOSTIL}.html"):
        conteudo = (rodada.site / nome).read_text(encoding="utf-8")
        assert f"FABRICA {ficticio.ATAQUE} S.A." in "".join(Leitor(conteudo).texto)
        assert ficticio.ATAQUE not in conteudo and "<img" not in conteudo and "onerror=alert(1)>" not in conteudo
    assert f"HOSPITAL {ficticio.ATAQUE_EM_ATRIBUTO}" in "".join(Leitor(conteudo).texto)


def test_politica_de_conteudo_scripts_e_estilo(tudo):
    estilo = (site.ESTATICOS / "estilo.css").read_text(encoding="utf-8")
    for nome, scripts in (("fornecedores.html", ["tema.js", "fornecedores.js"]), (f"fornecedor/{DISTRIBUIDORA}.html", ["../tema.js"])):
        conteudo = (tudo.site / nome).read_text(encoding="utf-8")
        leitor = Leitor(conteudo)
        politica, = [m["content"] for m in leitor.de("meta") if m.get("http-equiv") == "Content-Security-Policy"]
        assert politica == "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'"
        assert [m["src"] for m in leitor.de("script")] == scripts and "<style" not in conteudo
        assert not [a for _, atributos in leitor.marcas for a in atributos if a == "style" or a.startswith("on")]
        usadas = {classe for _, atributos in leitor.marcas for classe in (atributos.get("class") or "").split()}
        assert not [classe for classe in usadas if not re.search(rf"\.{classe}\b", estilo)]
        identificadores = [atributos["id"] for _, atributos in leitor.marcas if "id" in atributos]
        assert len(identificadores) == len(set(identificadores))


def test_lista_inteira_esta_na_pagina_sem_script(tudo):
    """O filtro só aparece se o script rodar, e lê a primeira célula: "20" não pode achar quem tem 20 registros."""
    pagina, script = html(tudo, "fornecedores.html"), (site.ESTATICOS / "fornecedores.js").read_text(encoding="utf-8")
    assert '<div class="busca" role="search" id="caixa-de-busca" hidden>' in pagina and "<tr hidden" not in pagina
    lista = pagina[pagina.index('<div id="lista-de-fornecedores">'):]
    assert lista.count("<tr>") == 1 + 3 and p.MEI not in lista  # a contagem por classe fica fora do que o filtro esconde
    for identificador in re.findall(r'getElementById\("(.*?)"\)', script):
        assert f'id="{identificador}"' in pagina
    assert "linha.cells[0]" in script
    assert re.search(r'<th scope="row"><a href="fornecedor/\w+\.html">.*?</a><small>CNPJ [0-9./-]+</small>' + FIM_DA_CELULA, lista)


@pytest.mark.parametrize("onde", ["dados/fornecedores.json", f"dados/fornecedor/{DISTRIBUIDORA}.json", "fornecedores.html",
                                  f"fornecedor/{DISTRIBUIDORA}.html"])
@pytest.mark.parametrize("segredo", [ficticio.NOMES_SECRETOS["mei"], ficticio.MEI, site.cnpj(ficticio.SLU), ficticio.CPF])
def test_varredura_le_os_arquivos_e_as_paginas_dos_fornecedores(tmp_path, monkeypatch, onde, segredo):
    registros = [*vendas(1, [10.0] * 2), registro(37, **DO_MEI),
                 registro(38, niFornecedor=ficticio.SLU, nomeFornecedor=ficticio.NOMES_SECRETOS["slu"])]
    if onde.endswith(".json"):
        original = perfil.calcular

        def com_vazamento(*argumentos):
            indice, resumos = original(*argumentos)
            (indice if onde == "dados/fornecedores.json" else resumos[DISTRIBUIDORA])["extra"] = [segredo]
            return indice, resumos
        monkeypatch.setattr(perfil, "calcular", com_vazamento)
    else:
        nome = "pagina_dos_fornecedores" if onde == "fornecedores.html" else "pagina_do_fornecedor"
        da_pagina = getattr(site, nome)
        monkeypatch.setattr(site, nome, lambda dados: da_pagina(dados).replace("</main>", f"<p>{segredo}</p></main>"))
    with pytest.raises(exportar.DadoPessoalNaSaida, match=re.escape(onde)) as erro:
        gerar.gerar(carga(registros, A), cadastro(), tmp_path / "site")
    assert segredo not in str(erro.value) and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("marca,na_pagina", [
    ("DISTRIBUIDORA MODELO LTDA", "nome do fornecedor"), ("Própria - distribuidora Modêlo Ltda.", "nome do fornecedor"),
    ("DISTRIBUIDORA MODELO", "DISTRIBUIDORA MODELO"), ("MODELO", "MODELO"), ("DISTRIBUIDORA MODELO LTDAS", "DISTRIBUIDORA MODELO LTDAS")])
def test_marca_que_repete_a_razao_social_so_aparece_na_pagina_do_fornecedor(tmp_path, marca, na_pagina):
    """As páginas de material e de órgão são lidas pelos buscadores e prometem o fornecedor só pelo CNPJ. Os arquivos trazem o campo da fonte."""
    gerar.gerar(carga(vendas(1, [10.0] * 20, marca=marca), A), cadastro(), tmp_path / "site")
    for nome in ("material/500.html", "orgao/100001.html"):
        pagina = (tmp_path / "site" / nome).read_text(encoding="utf-8")
        assert len(re.findall(rf"<td[^>]*>{na_pagina}{FIM_DA_CELULA}", pagina)) == 20 and (marca == na_pagina or marca not in pagina)
    dele = (tmp_path / f"site/fornecedor/{DISTRIBUIDORA}.html").read_text(encoding="utf-8")
    assert len(re.findall(rf"<td[^>]*>{re.escape(marca)}{FIM_DA_CELULA}", dele)) == 20
    dados = json.loads((tmp_path / "site/dados/pdm/500.json").read_text(encoding="utf-8"))
    assert {compra["marca"] for codigo in dados["codigos"] for unidade in codigo["unidades"] for compra in unidade["compras_recentes"]} == {marca}


def test_empresa_com_o_nome_de_um_mascarado_no_dela_nao_para_a_geracao(tmp_path):
    """A empresa que o cadastro confirma aparece, mesmo que o nome dela comece pelo de um MEI que também vende."""
    empresa = f"{ficticio.NOMES_SECRETOS['mei']} COMERCIO LTDA"
    registros = [*vendas(1, [10.0] * 2, nomeFornecedor=empresa), registro(37, **DO_MEI)]
    gerar.gerar(carga(registros, A), cadastro(), tmp_path / "site")
    pagina = (tmp_path / "site/fornecedores.html").read_text(encoding="utf-8")
    assert f">{empresa}</a><small>CNPJ {site.cnpj(DISTRIBUIDORA)}</small>" in pagina
    assert site.cnpj(ficticio.MEI) not in pagina and "66.777.888" not in pagina


# ---------- arquivos ----------

def test_arquivos_entram_no_manifesto_e_ficam_fora_dos_anexos(tudo):
    no_manifesto = {a["arquivo"]: a for a in json.loads((tudo.site / "dados/manifesto.json").read_text(encoding="utf-8"))["arquivos"]}
    esperados = {"dados/fornecedores.json": None, **{f"dados/fornecedor/{f['cnpj']}.json": f["registros"] for f in indice_de(tudo)["fornecedores"]}}
    assert {nome for nome in no_manifesto if "fornecedor" in nome} == set(esperados)
    for nome, registros in esperados.items():
        assert no_manifesto[nome].get("registros") == registros and no_manifesto[nome]["sha256"] == exportar.sha256(tudo.site / nome)
        assert no_manifesto[nome]["bytes"] == (tudo.site / nome).stat().st_size
    assert not [a.name for a in tudo.anexos.iterdir() if "fornecedor" in a.name]
    assert coletar.verificar_release(tudo.anexos)["registros"] == tudo.medidas["registros"] and tudo.medidas["conciliacao"]["fechou"] is True


def test_mesma_carga_da_os_mesmos_bytes_em_qualquer_ordem(tmp_path, tudo):
    outra = publicar(tmp_path, carga((REGISTROS_DE_A + REGISTROS_DE_B)[::-1], A, B), cadastro())
    for nome in ("fornecedores.html", "dados/fornecedores.json", *(f"{pasta}/{documento}{formato}" for documento in (DISTRIBUIDORA, INDUSTRIA)
                                                                   for pasta, formato in (("fornecedor", ".html"), ("dados/fornecedor", ".json")))):
        assert (tudo.site / nome).read_bytes() == (outra.site / nome).read_bytes()


def test_procedencia_cobre_as_classes_do_fornecedor(tmp_path):
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A, dia="2026-11-13"), cadastro())
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12"), base.anexos)
    dele = arquivo_de(segunda)
    assert (dele["coleta_inicio"][:10], dele["coleta_fim"][:10], dele["cadastro_do_cnpj"]) == ("2026-11-13", "2026-12-20", "2026-12")
    assert arquivo_de(segunda, INDUSTRIA)["coleta_fim"][:10] == "2026-11-13"  # só vendeu na classe mantida
    assert "Última coleta: 20/12/2026" in pagina_de(segunda) and "cadastro do CNPJ de 12/2026" in pagina_de(segunda)


def test_teto_do_site_conta_as_paginas_dos_fornecedores(tmp_path):
    medidas = gerar.gerar(carga(vendas(1, [10.0] * 5), A), cadastro(), tmp_path / "a")
    das_paginas = sum(a.stat().st_size for a in (tmp_path / "a").rglob(f"*{DISTRIBUIDORA}*"))
    assert das_paginas > 5_000
    with pytest.raises(exportar.SiteGrandeDemais):
        gerar.gerar(carga(vendas(1, [10.0] * 5), A), cadastro(), tmp_path / "b", teto=medidas["bytes_do_site"] - das_paginas)


# ---------- filtro de fornecedores no navegador (CNPJ alfanumérico e nome) ----------

_DOM_FORNECEDORES = """
const linhas = LINHAS.map(([nome, doc]) => {
  const pequeno = {textContent: "CNPJ " + doc};
  const celula = {textContent: nome + "CNPJ " + doc, querySelector: sel => sel === "small" ? pequeno : null};
  return {hidden: false, cells: [celula], nome};
});
const ouvintes = {};
const pecas = {
  busca: {value: "", addEventListener(ev, fn) { ouvintes[ev] = fn; }},
  situacao: {textContent: ""},
  "caixa-de-busca": {hidden: true},
  "lista-de-fornecedores": {querySelectorAll: () => linhas},
};
globalThis.document = {getElementById: id => pecas[id]};
globalThis.location = {search: "?q=" + encodeURIComponent(CONSULTA), pathname: "/fornecedores.html"};
globalThis.history = {replaceState() {}};
globalThis.setTimeout = fn => { fn(); return 1; };
globalThis.clearTimeout = () => {};
"""


def _filtrar_fornecedores(consulta: str, linhas: list[tuple[str, str]]) -> dict:
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("O teste do código do navegador exige Node")
    script = (f"const CONSULTA = {json.dumps(consulta)}, LINHAS = {json.dumps(linhas)};\n{_DOM_FORNECEDORES}\n"
              + (site.ESTATICOS / "fornecedores.js").read_text(encoding="utf-8")
              + "\nconsole.log(JSON.stringify({visiveis: linhas.filter(l => !l.hidden).map(l => l.nome), situacao: pecas.situacao.textContent}));\n")
    saida = subprocess.run([node, "-"], input=script, encoding="utf-8", capture_output=True, check=True)
    return json.loads(saida.stdout)


_FORNECEDORES_EXEMPLO = [
    ("DISTRIBUIDORA MODELO LTDA.", "33.444.555/0001-81"),
    ("ALFA PRODUTOS S/A", "AB.CDE.FGH/IJKL-12"),
    ("AUTO PEÇAS CENTRAL LTDA", "12.ABC.DEF/0001-34"),
    ("COMERCIO DELTA LTDA", "AB.12C.DEF/0001-56"),
]


@pytest.mark.parametrize("consulta,esperados", [
    ("AB.CDE.FGH/IJKL-12", ["ALFA PRODUTOS S/A"]),
    ("ABCDEFGHIJKL12", ["ALFA PRODUTOS S/A"]),
    ("abcdefghijkl12", ["ALFA PRODUTOS S/A"]),
    ("AB.CD", ["ALFA PRODUTOS S/A"]),
    ("CNPJ ABC", ["ALFA PRODUTOS S/A"]),
    ("CNPJ: AB.CD", ["ALFA PRODUTOS S/A"]),
    ("12.ABC", ["AUTO PEÇAS CENTRAL LTDA"]),
    ("12ABC", ["AUTO PEÇAS CENTRAL LTDA"]),
    ("CNPJ-12.ABC", ["AUTO PEÇAS CENTRAL LTDA"]),
    ("AB12", ["COMERCIO DELTA LTDA"]),
    ("CNPJ AB12", ["COMERCIO DELTA LTDA"]),
    ("334", ["DISTRIBUIDORA MODELO LTDA."]),
    ("33.444.555/0001-81", ["DISTRIBUIDORA MODELO LTDA."]),
    ("LTDA.", ["DISTRIBUIDORA MODELO LTDA.", "AUTO PEÇAS CENTRAL LTDA", "COMERCIO DELTA LTDA"]),
    ("AUTO", ["AUTO PEÇAS CENTRAL LTDA"]),
    ("auto pecas", ["AUTO PEÇAS CENTRAL LTDA"]),
    ("distribuidora modelo", ["DISTRIBUIDORA MODELO LTDA."]),
    ("", [nome for nome, _ in _FORNECEDORES_EXEMPLO]),
    ("ZZ.999", []),
])
def test_filtro_de_fornecedores_aceita_cnpj_alfanumerico_e_mantem_busca_por_nome(consulta, esperados):
    resultado = _filtrar_fornecedores(consulta, _FORNECEDORES_EXEMPLO)
    assert resultado["visiveis"] == esperados
    if not consulta:
        assert resultado["situacao"] == ""
    elif not esperados:
        assert "Nenhum fornecedor" in resultado["situacao"]


@pytest.mark.parametrize("endereco, digitados, esperado", [
    ("/fornecedores.html#lista", [" "], [["/fornecedores.html#lista", 0]] * 2),
    ("/fornecedores.html#lista", ["modelo", ""], [["/fornecedores.html#lista", 0], ["/fornecedores.html?q=modelo#lista", 1], ["/fornecedores.html#lista", 2]]),
    ("/fornecedores.html?q=modelo#lista", [""], [["/fornecedores.html?q=modelo#lista", 1], ["/fornecedores.html#lista", 2]]),
    ("/fornecedores.html", ["modelo", ""], [["/fornecedores.html", 0], ["/fornecedores.html?q=modelo", 1], ["/fornecedores.html", 2]]),
])
def test_filtro_de_fornecedores_preserva_a_ancora_do_endereco(endereco, digitados, esperado):
    pagina = f"const CONSULTA = '', LINHAS = {json.dumps(_FORNECEDORES_EXEMPLO)};\n{_DOM_FORNECEDORES}"
    assert enderecos_ao_digitar("fornecedores.js", pagina, endereco, digitados) == esperado


def test_pagina_do_fornecedor_desambigua_ancoras_colidentes_e_material_dividido(tmp_path, monkeypatch):
    comum = {"capacidadeUnidadeFornecimento": 0.0, "siglaUnidadeMedida": None}
    registros = (
        vendas(1, [10.0, 12.0, 14.0], siglaUnidadeFornecimento="CX/10", **comum)
        + vendas(20, [20.0, 22.0], siglaUnidadeFornecimento="CX-10", **comum)
        + vendas(40, [30.0] * 4, codigoItemCatalogo=101, siglaUnidadeFornecimento="UN", **comum)
    )
    for limite, pasta in ((site.DETALHES_NA_PAGINA, tmp_path / "inteiro"), (1, tmp_path / "dividido")):
        monkeypatch.setattr(site, "DETALHES_NA_PAGINA", limite)
        rodada = publicar(pasta, carga(registros, A), cadastro())
        pagina = (rodada.site / "fornecedor" / f"{DISTRIBUIDORA}.html").read_text(encoding="utf-8")
        material = (rodada.site / "material" / "500.html").read_text(encoding="utf-8")
        links = re.findall(r'<th scope="row"><a href="([^"]+)">MATERIAL DE EXEMPLO</a><small>100, ([^<]+)</small>' + FIM_DA_CELULA, pagina)
        por_unidade = {unidade: destino for destino, unidade in links}
        assert por_unidade == {
            "CX/10": "../material/500.html#codigo-100-cx-10",
            "CX-10": "../material/500.html#codigo-100-cx-10-2",
        }
        for destino in por_unidade.values():
            arquivo, _, parte = destino.partition("#")
            alvo = ((rodada.site / "fornecedor" / f"{DISTRIBUIDORA}.html").parent / arquivo).resolve()
            assert alvo.is_file() and alvo.read_text(encoding="utf-8").count(f'id="{parte}"') == 1
        assert material.count('id="codigo-100-cx-10"') == 1 and material.count('id="codigo-100-cx-10-2"') == 1
        if limite == 1:
            assert (rodada.site / "material" / "500-codigo-100-cx-10.html").is_file()
            assert (rodada.site / "material" / "500-codigo-100-cx-10-2.html").is_file()
    # Chamada direta sem `destinos` mantém o fallback por `ancora()`.
    direto = site.pagina_do_fornecedor(arquivo_de(rodada))
    assert "../material/500.html#codigo-100-cx-10" in direto
