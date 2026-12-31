"""Indicador de qualidade dos dados publicados: contas, recortes, versão anterior, retiradas, varredura e página. Sem rede."""
import json
import re
import socket
from pathlib import Path

import pytest

from investigacao import privacidade as p
from observatorio import coletar, exportar, fornecedores, gerar, precos, qualidade, site
from observatorio.retiradas import Retiradas
from tests import ficticio
from tests.ficticio import registro
from tests.test_observatorio_acervo import (A, B, REGISTROS_DE_A, REGISTROS_DE_B, cadastro, carga, de_b, linhas_de, publicar, segredos_em)
from tests.test_observatorio_site import FIM_DA_CELULA, Leitor

FRASE = ("Este indicador mede a qualidade dos dados publicados na fonte (preenchimento e usabilidade das unidades e critérios), nunca a "
         "conduta do órgão comprador.")
COLETA = "2026-11-13T04:14:12Z"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def tratadas(registros: list[dict]) -> list[dict]:
    """As linhas do tratamento, sem as colunas de fornecedor: o indicador não pode precisar delas."""
    juncao = precos.juntar([registros])["registros"]
    linhas = precos.tratar(juncao)
    fornecedores.aplicar(linhas, juncao, cadastro())
    return [{coluna: valor for coluna, valor in linha.items() if not coluna.startswith("fornecedor")} for linha in linhas]


def calcular(registros: list[dict], coletas: dict[int, str] | None = None) -> dict:
    return qualidade.calcular(tratadas(registros), {A: COLETA, B: COLETA, **(coletas or {})})


def contagens(medida: dict) -> dict:
    return {nome: parte["registros"] for nome, parte in medida.items()}


def ler(rodada) -> dict:
    return json.loads((rodada.site / "dados" / "qualidade.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def tudo(tmp_path_factory):
    return publicar(tmp_path_factory.mktemp("q"), carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), cadastro())


@pytest.fixture(scope="module")
def pagina(tudo) -> str:
    return (tudo.site / "qualidade.html").read_text(encoding="utf-8")


# ---------- contas ----------

def test_carga_ficticia_inteira_conferida_a_mao():
    geral = calcular(ficticio.registros())["geral"]
    assert geral["registros"] == 61
    # Um registro por maior desconto (55), um não confirmado (56) e dois de preço unitário sem preço (53 e 54).
    assert geral["criterio"] == {
        "preco_unitario": {"registros": 59, "parcela": 0.9672}, "maior_desconto": {"registros": 1, "parcela": 0.0164},
        "nao_confirmado": {"registros": 1, "parcela": 0.0164}, "nas_estatisticas": {"registros": 57, "parcela": 0.9344}}
    # Marcados: 50 e 51. A regra não se aplica aos quatro acima nem aos três da classe B, que têm poucos preços.
    assert contagens(geral["unidade"]) == {"utilizavel": 59, "a_conferir": 2, "sem_unidade": 0, "utilizavel_nao_avaliada": 7}
    # O registro 57 veio sem data, sem lugar e sem marca. As oito marcas omitidas contam como preenchidas.
    assert contagens(geral["campos"]) == {"data": 60, "uf": 60, "municipio": 60, "unidade": 61, "capacidade": 58, "marca": 60}
    assert geral["campos"]["marca"]["omitidas"] == 8


@pytest.mark.parametrize("criterio,desconto,esperado", [
    ("V", 0.0, "preco_unitario"), ("1", 0.0, "preco_unitario"), ("V", 5.0, "maior_desconto"), ("D", 0.0, "maior_desconto"),
    ("0", 0.0, "nao_confirmado"), ("", 0.0, "nao_confirmado")])
def test_cada_registro_tem_um_criterio_so(criterio, desconto, esperado):
    medida = calcular([registro(1, criterioJulgamento=criterio, percentualMaiorDesconto=desconto)])["geral"]["criterio"]
    assert {nome: medida[nome]["registros"] for nome in ("preco_unitario", "maior_desconto", "nao_confirmado")} == {
        "preco_unitario": 0, "maior_desconto": 0, "nao_confirmado": 0, esperado: 1}
    assert medida["nas_estatisticas"]["registros"] == (esperado == "preco_unitario")


SEM_UNIDADE = {"siglaUnidadeFornecimento": None, "siglaUnidadeMedida": None, "capacidadeUnidadeFornecimento": 0.0}


def test_unidade_separa_quem_nao_tem_quem_esta_marcado_e_quem_a_regra_nao_avaliou():
    com_marca = [registro(chave) for chave in range(1, 21)] + [registro(21, precoUnitario=1200.0, quantidade=1.0)]
    poucos = [registro(31, siglaUnidadeFornecimento="FR", capacidadeUnidadeFornecimento=5.0, siglaUnidadeMedida="ML")]
    # Sem unidade nenhuma, e um deles com a marca de lote: conta uma vez só, em quem não tem unidade.
    vazios = [registro(chave, **SEM_UNIDADE) for chave in range(41, 61)] + [registro(61, **SEM_UNIDADE, precoUnitario=1200.0, quantidade=1.0)]
    linhas = tratadas(com_marca + poucos + vazios)
    assert {linha["registro"] for linha in linhas if linha["unidade_a_conferir"]} == {21, 61}
    medida = qualidade.calcular(linhas, {A: COLETA})["geral"]
    assert contagens(medida["unidade"]) == {"utilizavel": 21, "a_conferir": 1, "sem_unidade": 21, "utilizavel_nao_avaliada": 1}
    assert sum(medida["unidade"][nome]["registros"] for nome in ("utilizavel", "a_conferir", "sem_unidade")) == medida["registros"]
    assert medida["campos"]["unidade"]["registros"] == 22


@pytest.mark.parametrize("sigla,capacidade,medida,preenchidos,de", [
    ("EMB", 5.0, "KG", 1, 1), ("EMB", 0.0, "KG", 0, 1), ("EMB", None, "KG", 0, 1),  # embalagem com medida: zero é falta
    ("KG", 0.0, None, 0, 0), ("UN", 0.0, None, 0, 0),                               # a unidade é a medida: zero é o normal
    (None, 0.0, None, 0, 0), ("CX", 50.0, None, 0, 0)])                             # sem unidade; com a capacidade e sem a medida
def test_capacidade_so_conta_na_embalagem_que_tem_medida(sigla, capacidade, medida, preenchidos, de):
    campo = calcular([registro(1, siglaUnidadeFornecimento=sigla, capacidadeUnidadeFornecimento=capacidade,
                               siglaUnidadeMedida=medida)])["geral"]["campos"]["capacidade"]
    assert (campo["registros"], campo["de"], campo["parcela"]) == (preenchidos, de, preenchidos / de if de else None)


@pytest.mark.parametrize("marca,preenchida", [
    ("ACME", 1), ("X", 1), ("3", 1), ("não se aplica", 1), ("Conforme edital", 1),  # a regra não interpreta o texto
    (None, 0), ("", 0), ("  ", 0), ("-", 0), ("...", 0), ("*", 0)])
def test_marca_preenchida_tem_ao_menos_uma_letra_ou_algarismo(marca, preenchida):
    campo = calcular([registro(1, marca=marca)])["geral"]["campos"]["marca"]
    assert (campo["registros"], campo["omitidas"]) == (preenchida, 0)


def test_marca_omitida_pelo_site_nao_conta_contra_a_fonte():
    """A mesma compra, com a marca que traz o nome de quem vendeu e com uma marca comum, dá o mesmo preenchimento."""
    pessoa = {"niFornecedor": ficticio.CPF, "nomeFornecedor": ficticio.NOMES_SECRETOS["pf"]}
    omitida, comum = (calcular([registro(1, **pessoa, marca=marca), registro(2, marca=None)])["geral"]["campos"]["marca"]
                      for marca in ("Fulana Secreta", "ACME"))
    assert (omitida["registros"], omitida["parcela"], omitida["omitidas"]) == (1, 0.5, 1)
    assert (comum["registros"], comum["parcela"], comum["omitidas"]) == (1, 0.5, 0)


def test_campos_de_data_e_lugar():
    medida = calcular([registro(1), registro(2, dataCompra=None), registro(3, estado=None), registro(4, codigoMunicipio=None, municipio=None)])
    assert {nome: medida["geral"]["campos"][nome]["parcela"] for nome in ("data", "uf", "municipio")} == {
        "data": 0.75, "uf": 0.75, "municipio": 0.75}


# ---------- idade ----------

def test_idade_vai_da_compra_ao_fim_da_coleta_da_classe():
    datas = ["2026-11-13", "2026-11-03", "2026-11-14", None]  # no dia da coleta, dez dias antes, um dia depois e sem data
    idade = calcular([registro(i, dataCompra=quando) for i, quando in enumerate(datas, 1)])["geral"]["idade"]
    assert idade == {"registros": 2, "compras_depois_da_coleta": 1, "da_mais_recente": 0, "q1": None, "mediana": None, "q3": None,
                     "da_mais_antiga": 10}


@pytest.mark.parametrize("fim,recente", [("2026-11-13T01:30:00Z", 0), ("2026-11-13T02:59:59Z", 0), ("2026-11-13T03:00:00Z", 1)])
def test_dia_da_coleta_e_o_de_brasilia(fim, recente):
    """A coleta é anotada em UTC, e a data da compra é a daqui: às 22h30 do dia 12, a compra do dia 12 é de hoje."""
    idade = calcular([registro(1, dataCompra="2026-11-12"), registro(2, dataCompra="2026-11-13")], {A: fim})["geral"]["idade"]
    assert (idade["da_mais_antiga"], idade["compras_depois_da_coleta"]) == (recente, 1 - recente)


def test_idade_so_tem_quartis_com_registros_suficientes():
    registros = [registro(i, dataCompra=f"2026-11-{i:02d}") for i in range(1, 13)] + [registro(i, dataCompra="2026-11-13") for i in range(13, 20)]
    assert calcular(registros)["geral"]["idade"]["mediana"] is None
    idade = calcular([*registros, registro(20, dataCompra="2026-11-13")])["geral"]["idade"]
    assert (idade["q1"], idade["mediana"], idade["q3"], idade["da_mais_antiga"]) == (0.0, 2.5, 7.2, 12)


def test_sem_nenhuma_data_nao_ha_idade(tmp_path):
    rodada = publicar(tmp_path, carga([registro(1, dataCompra=None)], A), cadastro())
    assert ler(rodada)["geral"]["idade"]["da_mais_recente"] is None
    assert "Nenhum registro desta carga traz a data da compra" in (rodada.site / "qualidade.html").read_text(encoding="utf-8")


def test_so_com_datas_depois_da_coleta_a_pagina_nao_diz_que_falta_data(tmp_path):
    rodada = publicar(tmp_path, carga([registro(1, dataCompra="2026-12-14"), registro(2, dataCompra=None)], A), cadastro())
    pagina = (rodada.site / "qualidade.html").read_text(encoding="utf-8")
    assert "1 registro traz uma data de compra posterior à coleta" in pagina and "traz a data da compra" not in pagina


def test_nada_se_diz_medida_de_atraso(tudo, pagina):
    """A fonte não informa quando publicou. O arquivo não tem campo de atraso, e a página diz por quê."""
    assert not re.search("atras|public", " ".join(re.findall(r'"([a-z_0-9]+)":', json.dumps(ler(tudo)))))
    assert "Isso não é atraso de publicação" in pagina
    assert "o atraso de publicação não é medido" in " ".join((tudo.site / "metodologia.html").read_text(encoding="utf-8").split())


# ---------- recortes ----------

def test_recortes_somam_o_geral_e_batem_com_a_conta_separada():
    registros = ficticio.registros() + [registro(200, esfera="M", estado="SP", codigoUasg="1"), registro(201, esfera=None, estado="AC")]
    feito = calcular(registros)
    for nome, coluna, campo in (("por_esfera", "esfera", "esfera"), ("por_uf", "uf", "estado"), ("por_classe", "classe", "codigoClasse")):
        assert sum(parte["registros"] for parte in feito[nome]) == feito["geral"]["registros"] == 63
        for parte in feito[nome]:
            if coluna == "classe":  # as marcas são por grupo de código e unidade, que nunca cruza classes
                sozinha = calcular([r for r in registros if r[campo] == parte[coluna]])["geral"]
                assert {chave: parte[chave] for chave in sozinha} == sozinha
            assert contagens(parte["criterio"])["preco_unitario"] <= parte["registros"]
    assert [parte["esfera"] for parte in feito["por_esfera"]] == ["F", "M", None]
    assert [parte["nome"] for parte in feito["por_esfera"]] == ["Federal", "Municipal", None]
    assert [parte["uf"] for parte in feito["por_uf"]] == ["AC", "PA", "SP", None]  # o 57 veio sem UF
    assert [(parte["classe"], parte["nome"], parte["registros"]) for parte in feito["por_classe"]][0] == (A, "ARTIGOS DE EXEMPLO", 60)


def test_recorte_por_uf_conta_so_a_uf():
    registros = [registro(1, estado="SP"), registro(2, estado="SP", criterioJulgamento="D", marca=None),
                 registro(3, estado="AC", codigoMunicipio=None, municipio=None)]
    ac, sp = calcular(registros)["por_uf"]
    assert (sp["criterio"]["preco_unitario"]["parcela"], sp["campos"]["marca"]["parcela"], sp["campos"]["municipio"]["parcela"]) == (0.5, 0.5, 1.0)
    assert (ac["criterio"]["preco_unitario"]["parcela"], ac["campos"]["marca"]["parcela"], ac["campos"]["municipio"]["parcela"]) == (1.0, 1.0, 0.0)


def da_uasg(codigo: str, nome: str, primeira: int, quantos: int, **campos) -> list[dict]:
    return [registro(chave, codigoUasg=codigo, nomeUasg=nome, **campos) for chave in range(primeira, primeira + quantos)]


def test_unidade_compradora_so_entra_com_o_minimo_de_registros():
    registros = [*da_uasg("000002", "HOSPITAL B", 100, 20), *da_uasg("000001", "ESCOLA A", 200, 19), *da_uasg("000003", "PREFEITURA C", 300, 25)]
    feito = calcular(registros)
    assert qualidade.MINIMO_DE_REGISTROS == 20 and feito["unidades_compradoras"] == 3
    assert [(c["uasg"], c["nome"], c["registros"]) for c in feito["por_unidade_compradora"]] == [
        ("000002", "HOSPITAL B", 20), ("000003", "PREFEITURA C", 25)]


def test_nome_da_unidade_compradora_e_o_da_compra_mais_recente():
    registros = [*da_uasg("1", "NOME NOVO", 1, 1, dataCompra="2026-06-01"), *da_uasg("1", "NOME ANTIGO", 2, 19, dataCompra="2024-01-01"),
                 *da_uasg("1", None, 50, 1, dataCompra="2026-07-01")]
    compradora, = calcular(registros)["por_unidade_compradora"]
    assert compradora["nome"] == "NOME NOVO"


def test_nome_da_classe_vem_de_quem_o_traz(tmp_path):
    feito = calcular([registro(1, nomeClasse=None, dataCompra="2026-06-01"), registro(2, dataCompra="2026-05-01"),
                      registro(3, nomeClasse="NOME ANTIGO", dataCompra="2025-01-01")])
    assert feito["por_classe"][0]["nome"] == "ARTIGOS DE EXEMPLO"
    gerar.gerar(carga([registro(1, nomeClasse=None)], A), cadastro(), tmp_path / "s")
    assert re.search(rf'<th scope="row">{A}, sem nome{FIM_DA_CELULA}', (tmp_path / "s" / "qualidade.html").read_text(encoding="utf-8"))


# ---------- versão anterior, retiradas e cadastro ----------

def test_classes_mantidas_dao_o_mesmo_indicador_de_uma_coleta_so(tmp_path, tudo):
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A), cadastro())
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro(), base.anexos)
    do_indicador = {"geral", "por_esfera", "por_uf", "por_classe", "por_unidade_compradora", "unidades_compradoras"}
    acumulado, direto = ler(segunda), ler(tudo)
    assert {nome: acumulado[nome] for nome in do_indicador} == {nome: direto[nome] for nome in do_indicador}
    assert acumulado["versao_anterior"]["registros"] == 58 and "versao_anterior" not in direto
    assert coletar.verificar_release(segunda.anexos)["registros"] == 66


def test_idade_da_classe_mantida_usa_a_data_da_coleta_dela(tmp_path):
    base = publicar(tmp_path / "1", carga([registro(1, dataCompra="2026-11-03")], A, dia="2026-11-13"), cadastro())
    segunda = publicar(tmp_path / "2", carga([de_b(201, dataCompra="2026-12-15")], B, dia="2026-12-20"), cadastro(), base.anexos)
    feito = ler(segunda)
    assert {c["classe"]: c["idade"]["da_mais_recente"] for c in feito["por_classe"]} == {A: 10, B: 5}
    assert (feito["geral"]["idade"]["da_mais_recente"], feito["geral"]["idade"]["da_mais_antiga"]) == (5, 10)


def test_pedido_de_retirada_nao_muda_o_indicador(tmp_path, tudo, historico_privado):
    """O pedido tira o fornecedor. Da marca do registro retirado só muda quem a omite: ela continua contada como publicada."""
    da_carga = carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B)
    por_cnpj = publicar(tmp_path / "c", da_carga, cadastro(), pedidos=Retiradas(raizes=frozenset({"33444555"}), pedidos=1))
    assert ler(por_cnpj) == ler(tudo)
    historico_privado.unlink()  # ensaios independentes sobre a mesma carga original
    por_registro = publicar(tmp_path / "r", da_carga, cadastro(), pedidos=Retiradas(registros=frozenset({1, 2}), pedidos=1))
    antes, depois = ler(tudo)["geral"], ler(por_registro)["geral"]
    assert depois["campos"]["marca"] == {**antes["campos"]["marca"], "omitidas": antes["campos"]["marca"]["omitidas"] + 2}
    assert {nome: depois[nome] for nome in ("criterio", "unidade", "idade")} == {nome: antes[nome] for nome in ("criterio", "unidade", "idade")}
    historico_privado.unlink()
    base = publicar(tmp_path / "1", carga(REGISTROS_DE_A, A), cadastro())
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro(), base.anexos, Retiradas(raizes=frozenset({"33444555"}), pedidos=1))
    assert ler(segunda)["geral"] == antes
    for pasta in (por_cnpj.site, segunda.site):
        assert segredos_em(pasta, ("DISTRIBUIDORA", ficticio.DISTRIBUIDORA, *ficticio.PALAVRAS_SECRETAS)) == []


def test_sem_o_cadastro_so_muda_quantas_marcas_sao_omitidas(tmp_path, tudo):
    sem = ler(publicar(tmp_path, carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), fornecedores.SEM_CADASTRO))["geral"]
    com = ler(tudo)["geral"]
    assert sem["campos"]["marca"]["omitidas"] > com["campos"]["marca"]["omitidas"]
    sem["campos"]["marca"]["omitidas"] = com["campos"]["marca"]["omitidas"]
    assert sem == com


# ---------- arquivo, varredura e versão ----------

def test_arquivo_entra_no_manifesto_e_nao_vai_para_os_anexos(tudo):
    arquivos = {a["arquivo"]: a for a in json.loads((tudo.site / "dados/manifesto.json").read_text(encoding="utf-8"))["arquivos"]}
    assert arquivos["dados/qualidade.json"]["sha256"] == exportar.sha256(tudo.site / "dados/qualidade.json")
    assert "qualidade.json" not in {a.name for a in tudo.anexos.iterdir()}
    assert coletar.verificar_release(tudo.anexos)["registros"] == len(linhas_de(tudo.anexos))
    feito = ler(tudo)
    assert (feito["o_que_mede"], feito["minimo_de_registros"], feito["coleta_fim"]) == (FRASE, 20, COLETA)


def test_nenhum_dado_de_fornecedor_no_arquivo_nem_na_pagina(tudo, pagina):
    textos = (json.dumps(ler(tudo), ensure_ascii=False).upper(), pagina.upper())
    dos_que_tem_nome = (ficticio.DISTRIBUIDORA, site.cnpj(ficticio.DISTRIBUIDORA), "DISTRIBUIDORA", ficticio.INDUSTRIA, "INDUSTRIA")
    for texto in textos:
        assert not [s for s in (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, *dos_que_tem_nome) if s in texto]
    assert "fornecedor" not in "".join(re.findall(r'"([a-z_0-9]+)":', json.dumps(ler(tudo))))
    assert p.PESSOA_JURIDICA not in pagina


@pytest.mark.parametrize("onde", ["dados/qualidade.json", "qualidade.html"])
@pytest.mark.parametrize("segredo", [ficticio.NOMES_SECRETOS["mei"], ficticio.MEI, ficticio.CPF])
def test_varredura_le_o_arquivo_e_a_pagina(tmp_path, monkeypatch, onde, segredo):
    if onde.endswith(".json"):
        original = qualidade.calcular
        monkeypatch.setattr(qualidade, "calcular", lambda *a: {**original(*a), "extra": [segredo]})
    else:
        original_da_pagina = site.pagina_da_qualidade
        monkeypatch.setattr(site, "pagina_da_qualidade", lambda q: original_da_pagina(q).replace("</main>", f"<p>{segredo}</p></main>"))
    with pytest.raises(exportar.DadoPessoalNaSaida, match=re.escape(onde)) as erro:
        gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "site")
    assert segredo not in str(erro.value) and list(tmp_path.iterdir()) == []


def test_mesma_carga_da_os_mesmos_bytes_em_qualquer_ordem(tmp_path, tudo):
    registros = REGISTROS_DE_A + REGISTROS_DE_B
    outra = publicar(tmp_path, carga(registros[::-1], A, B), cadastro())
    for nome in ("dados/qualidade.json", "qualidade.html", "metodologia.html"):
        assert (outra.site / nome).read_bytes() == (tudo.site / nome).read_bytes()


# ---------- página ----------

def test_frase_do_que_o_indicador_mede_abre_a_pagina_e_a_metodologia(tudo, pagina):
    assert qualidade.O_QUE_MEDE == FRASE
    assert FRASE in pagina[:pagina.index("<h2")]
    metodologia = (tudo.site / "metodologia.html").read_text(encoding="utf-8")
    secao = metodologia[metodologia.index('id="qualidade"'):]
    assert FRASE in secao[:secao.index("<h2")] and 'href="qualidade.html"' in secao


def test_menu_de_todas_as_paginas_leva_a_qualidade(tudo):
    for caminho in tudo.site.rglob("*.html"):
        raiz = "../" if caminho.parent != tudo.site else ""
        assert f'href="{raiz}qualidade.html"' in caminho.read_text(encoding="utf-8")


def test_pagina_sem_estilo_nem_script_embutido(pagina):
    leitor = Leitor(pagina)
    politica, = [m["content"] for m in leitor.de("meta") if m.get("http-equiv") == "Content-Security-Policy"]
    assert politica == ("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'")
    assert "<style" not in pagina and not re.search(r"<script(?![^>]* src=)", pagina)
    assert [m["src"] for m in leitor.de("script")] == ["tema.js"] and [m["href"] for m in leitor.de("link")] == [
        "icone.svg", "estilo.css", "feed.xml"]
    assert not [nome for _, atributos in leitor.marcas for nome in atributos if nome == "style" or nome.startswith("on")]


def test_classes_da_pagina_existem_no_estilo(pagina):
    estilo = (site.ESTATICOS / "estilo.css").read_text(encoding="utf-8")
    usadas = {classe for _, atributos in Leitor(pagina).marcas for classe in (atributos.get("class") or "").split()}
    assert {"parcelas", "medidas", "trilho", "rotulo"} <= usadas
    assert not [classe for classe in usadas if not re.search(rf"\.{classe}\b", estilo)]


def test_graficos_mostram_as_contagens_do_arquivo(tudo, pagina):
    geral, total = ler(tudo)["geral"], ler(tudo)["geral"]["registros"]
    for rotulo, parte in (("Preço unitário", geral["criterio"]["preco_unitario"]), ("Utilizável", geral["unidade"]["utilizavel"]),
                          ("Marca", geral["campos"]["marca"])):
        assert f"<title>{rotulo}: {parte['registros']} de {total} registros</title>" in pagina
        assert re.search(rf'<th scope="row">{rotulo}<td class="num">{parte["registros"]}<td class="num">{total}{FIM_DA_CELULA}', pagina)
    largura = re.search(r'd="M0 24h([0-9.]+)q[^"]*"><title>Preço unitário', pagina)
    assert float(largura[1]) + 4 == pytest.approx(geral["criterio"]["preco_unitario"]["registros"] / total * site.LARGURA, abs=0.1)


@pytest.mark.parametrize("parte,total,texto", [
    (0, 0, "não se aplica"), (3, 4, "3 de 4"), (0, 19, "0 de 19"), (20, 20, "100,0%"), (0, 20, "0,0%"), (1, 3000, "menos de 0,1%"),
    (2999, 3000, "mais de 99,9%"), (3000, 3000, "100,0%"), (1, 2000, "menos de 0,1%"), (15, 20, "75,0%")])
def test_percentual_nao_arredonda_para_tudo_nem_para_nada(parte, total, texto):
    assert site.de_um_total(parte, total) == texto


def nomes_da_tabela(pagina: str, titulo: str) -> list[str]:
    tabela = pagina[pagina.index(f"<h2>{titulo}</h2>"):]
    return re.findall(r'<th scope="row">(.*?)' + FIM_DA_CELULA, tabela[:tabela.index("</table>")])


def test_nenhuma_lista_e_ordenada_por_resultado(tmp_path, monkeypatch):
    """A unidade com a pior publicação não vai para o fim nem para o começo: vale o alfabeto."""
    registros = [*da_uasg("9", "Água Limpa", 1, 20, estado="TO", marca=None), *da_uasg("5", "ZELO", 100, 40, estado="AC"),
                 *da_uasg("7", "MEIO", 200, 30, estado="SP", criterioJulgamento="D")]
    gerar.gerar(carga(registros, A), cadastro(), tmp_path / "s")
    pagina = (tmp_path / "s" / "qualidade.html").read_text(encoding="utf-8")
    assert nomes_da_tabela(pagina, "Por unidade compradora") == ["Água Limpa<small>9</small>", "MEIO<small>7</small>", "ZELO<small>5</small>"]
    assert nomes_da_tabela(pagina, "Por estado") == ["AC", "SP", "TO"]
    assert "Unidades com 20 registros ou mais" in pagina
    # Com unidades demais, entram as que têm mais registros, ainda em ordem alfabética, e o arquivo traz todas.
    monkeypatch.setattr(site, "COMPRADORAS_NA_PAGINA", 2)
    curta = site.pagina_da_qualidade(json.loads((tmp_path / "s" / "dados" / "qualidade.json").read_text(encoding="utf-8")))
    assert nomes_da_tabela(curta, "Por unidade compradora") == ["MEIO<small>7</small>", "ZELO<small>5</small>"]
    assert "As 2 com mais registros, entre as 3 que têm 20 ou mais; o arquivo traz todas" in curta


def test_texto_hostil_da_fonte_chega_escapado(tmp_path):
    registros = [*da_uasg("<b>1</b>", ficticio.ATAQUE, 1, 20, nomeClasse=ficticio.ATAQUE_EM_ATRIBUTO)]
    gerar.gerar(carga(registros, A), cadastro(), tmp_path / "s")
    conteudo = (tmp_path / "s" / "qualidade.html").read_text(encoding="utf-8")
    texto = "".join(Leitor(conteudo).texto)
    for original in (ficticio.ATAQUE, ficticio.ATAQUE_EM_ATRIBUTO, "<b>1</b>"):
        assert original in texto and original not in conteudo


def test_sem_unidade_compradora_suficiente_a_pagina_diz(tmp_path):
    gerar.gerar(carga([registro(1)], A), cadastro(), tmp_path / "s")
    pagina = Path(tmp_path / "s" / "qualidade.html").read_text(encoding="utf-8")
    assert "Nenhuma tem 20 registros ou mais nesta carga" in pagina and "1 registro desta carga" in pagina
