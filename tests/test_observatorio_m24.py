"""Medição 24: Banco de Preços em Saúde, com dados inventados, e o resultado versionado. Sem rede."""
import json
import math
import re
import socket
import traceback
import zipfile
from collections import Counter
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from investigacao import m24_bps as m24
from investigacao.coleta import Coletor, carregar_catalogo
from investigacao.comum import PASTA_RESULTADOS
from investigacao.m23_tribunais_e_controle import MedicaoParada, Pessoas
from observatorio import bps
from observatorio import referencias as ref
from tests.ficticio import CPF, DISTRIBUIDORA, HOSTIL, INDUSTRIA, NOMES_SECRETOS, PALAVRAS_SECRETAS
from tests.test_observatorio_bps import AMPOLA, registro, zipar

RESULTADO = PASTA_RESULTADOS / "m24_bps.json"
CSV_DE_2026 = m24.ARQUIVOS_DO_PORTAL + "csv/2026_csv.zip"
PDF = m24.ARQUIVOS_DO_PORTAL + "Metadados.pdf"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def limpo(conteudo) -> bool:
    texto = json.dumps(conteudo, ensure_ascii=False, default=str)
    return not any(segredo in texto for segredo in (CPF, DISTRIBUIDORA, INDUSTRIA, HOSTIL, *PALAVRAS_SECRETAS))


def ler(pasta: Path, *registros) -> list[bps.PrecoEmSaude]:
    return list(bps.ler_precos([zipar(pasta, registros)]))


# ---------- páginas ----------

def pagina_do_portal(*recursos, nome="bps") -> str:
    conjunto = {"name": nome, "resources": [{"format": formato, "url": endereco} for formato, endereco in recursos], "license_id": "",
                "metadata_modified": "2026-12-25T09:00:57", "extras": [{"key": "Frequência de atualização:", "value": "Semestral"}]}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"pageProps": conjunto}})}</script></html>'


def test_enderecos_saem_da_pagina_do_portal():
    conjunto = m24.ler_conjunto(pagina_do_portal(("PDF", PDF), ("CSV", CSV_DE_2026), ("JSON", m24.ARQUIVOS_DO_PORTAL + "json/2026_json.zip")))
    assert m24.arquivos_do_portal(conjunto) == {"bases/2026_csv.zip": CSV_DE_2026, m24.METADADOS: PDF}


@pytest.mark.parametrize("recursos", [
    [("PDF", PDF), ("CSV", "https://s3.sa-east-1.amazonaws.com/outro/BPS/csv/2026_csv.zip")], [("PDF", "https://exemplo.com/a.pdf"), ("CSV", CSV_DE_2026)],
    [("CSV", CSV_DE_2026)], [("PDF", PDF)], [("PDF", PDF), ("CSV", m24.ARQUIVOS_DO_PORTAL + "csv/tudo.zip")]])
def test_recurso_inesperado_para_a_medicao(recursos):
    with pytest.raises(MedicaoParada):
        m24.arquivos_do_portal(m24.ler_conjunto(pagina_do_portal(*recursos)))


@pytest.mark.parametrize("pagina", ["<html></html>", pagina_do_portal(("PDF", PDF), nome="outro"), pagina_do_portal()])
def test_pagina_sem_o_conjunto(pagina):
    with pytest.raises(MedicaoParada, match="não traz o conjunto"):
        m24.ler_conjunto(pagina)


def test_origem():
    base = "<p>Registro de Compras Compilado{} - Ano Base {}</p><p>Bases anuais compiladas do Ministério da Saúde.</p><span>publicado {}</span>"
    paginas = dict.fromkeys(m24.PAGINAS, "") | {
        "paginas/bps.html": "registra compras públicas e privadas", "paginas/arquivo_2023_2024.html": "Bases - 2023 a 2024.xlsx",
        "paginas/bases.html": "em formato CSV" + base.format("s", "2023-2024", "24/02/2025 17h34")
                              + "<a>Creative Commons Atribuição-SemDerivações 3.0 Não Adaptada</a>",
        "paginas/bases_2.html": base.format("", "1997", "17/03/2023 15h43"), "paginas/dados_abertos.html": '<a href="http://dadosabertos.saude.gov.br">x</a>'}
    origem = m24.descrever_origem(paginas, pagina_do_portal(("PDF", PDF), ("CSV", CSV_DE_2026)))
    bases = origem["pagina_das_bases"]
    assert bases["mais_novas"] == [{"ano_base": "2023-2024", "publicada_em": "2025-02-24"}, {"ano_base": "1997", "publicada_em": "2023-03-17"}]
    assert bases["diz_que_o_formato_e_csv"] and bases["arquivo_mais_novo_e_xlsx"] and not bases["aponta_para_o_portal"]
    assert bases["licenca_no_rodape"] == "CC BY-ND 3.0" and origem["bps_aceita_compra_privada"]
    assert origem["portal"]["licenca_no_campo_do_conjunto"] == "vazio" and origem["portal"]["frequencia_declarada"] == "Semestral"
    assert origem["portal"]["achado_pela_pagina_de_dados_abertos"] and origem["portal"]["licenca_no_rodape"] == "não achada"


# ---------- arquivos inteiros e privacidade ----------

def test_contagens_do_ano_sem_ninguem_no_resultado(tmp_path):
    caminho = zipar(tmp_path, [
        registro(1), registro(2, tp_compra="JUDICIAL", cnpj_instituicao=HOSTIL, sg_uf="RO"), registro(3, ds_observacao="", dt_insercao=""),
        registro(4, tp_compra="JUDICIAL", ds_observacao=""), registro(5, no_fornecedor=f"{NOMES_SECRETOS['mei']} {CPF}", ds_observacao="impaciente"),
        registro(6, tp_compra="JUDICIAL", ds_observacao="Ação do paciente X. Y. Z.")])
    pessoas = Pessoas()
    brutos, contas, codigos = m24.ler_brutos({2026: caminho}, pessoas)
    ano, gente = m24.descrever_ano(contas[2026]), m24.descrever_pessoas(contas.values())
    assert (ano["registros"], ano["municipios"], ano["compradores"], ano["compras"], ano["codigos"]) == (6, 2, 2, 2, 1)
    assert ano["dias_da_compra_ao_registro"]["n"] == 5 and ano["dias_da_compra_ao_registro"]["mediana"] == 66 and ano["ultima_insercao"] == "2026-05-15"
    assert (gente["compras_judiciais"], gente["judiciais_com_observacao"], gente["observacao_que_cita_paciente_em_compra_judicial"],
            gente["observacao_que_cita_paciente_nas_outras"], gente["observacao_com_numero_no_formato_de_cpf"],
            gente["observacao_com_iniciais_logo_depois_de_citar_o_paciente"]) == (3, 2, 2, 1, 2, 1)
    assert gente["razao_social_do_fornecedor_com_11_digitos"] == 1 and gente["fornecedor_com_documento_que_nao_e_cnpj_valido"] == 0
    assert sum(gente["registros_por_classe_do_fornecedor_so_pelo_documento_e_pelo_nome"].values()) == 6
    assert len(brutos) == 6 and sum(linha.judicial for linha in brutos) == 3 and codigos[268856][1] == "8001"
    assert limpo([ano, gente, codigos])
    assert {DISTRIBUIDORA, HOSTIL, INDUSTRIA} <= pessoas.documentos and NOMES_SECRETOS["slu"] in pessoas.nomes


@pytest.mark.parametrize("observacao, cita, iniciais", [
    ("Compra judicial - Autor: J. S.", 1, 1), ("Autora: Maria", 1, 0), ("autor:X. Y.", 1, 1), ("Autora : X. Y.", 1, 1), ("AUTOR:", 1, 0),
    ("para a paciente X.Y.Z., conforme laudo", 1, 1), ("Beneficiário: x", 1, 0), ("em favor de X. Y.", 1, 1), ("Uso autorizado", 0, 0),
    ("Coautor: X. Y.", 0, 0), ("impaciente", 0, 0), ("fornecedor autor da proposta", 0, 0), ("", 0, 0)])
def test_citacao_a_paciente(observacao, cita, iniciais):
    contagem = Counter()
    linha = dict.fromkeys(bps.COLUNAS, "") | {"ds_observacao": observacao, "tp_compra": bps.JUDICIAL, "cnpj_fornecedor": DISTRIBUIDORA}
    m24.contar_pessoas(linha, contagem)
    assert contagem["observacao_que_cita_paciente_em_compra_judicial"] == cita
    assert contagem["observacao_com_iniciais_logo_depois_de_citar_o_paciente"] == iniciais


def test_documento_pontuado_e_processo_vazio_nao_mudam_as_contas(tmp_path):
    pontuado = f"{INDUSTRIA[:2]}.{INDUSTRIA[2:5]}.{INDUSTRIA[5:8]}/{INDUSTRIA[8:12]}-{INDUSTRIA[12:]}"
    brutos, contas, _ = m24.ler_brutos({2026: zipar(tmp_path, [
        registro(1), registro(2, cnpj_instituicao=pontuado), registro(3, nu_processo_compra=""), registro(4, nu_processo_compra=" ")])}, Pessoas())
    ano = m24.descrever_ano(contas[2026])
    assert {linha.comprador for linha in brutos} == {INDUSTRIA} and (ano["compradores"], ano["compras"]) == (1, 3)


@pytest.mark.parametrize("vazamento", [CPF, DISTRIBUIDORA, INDUSTRIA, NOMES_SECRETOS["mei"], NOMES_SECRETOS["slu"].title()])
def test_a_trava_conhece_todos_os_documentos_e_nomes_do_arquivo(tmp_path, vazamento):
    pessoas = Pessoas()
    m24.ler_brutos({2026: zipar(tmp_path, [registro()])}, pessoas)
    pessoas.conferir("LOSARTANA POTÁSSICA, DOSAGEM: 50 MG")
    with pytest.raises(MedicaoParada) as erro:
        pessoas.conferir(json.dumps({"x": f"y {vazamento} z"}))
    assert limpo(str(erro.value))


@pytest.mark.parametrize("campo", ["co_catmat", "co_pdm", "vl_preco_unitario", "qt_medicamento", "dt_compra", "dt_insercao"])
@pytest.mark.parametrize("valor", ["111.222.333" + "-44", f"{CPF} {NOMES_SECRETOS['pf']}"])
def test_campo_invalido_em_compra_judicial_para_sem_mostrar_o_conteudo(tmp_path, campo, valor):
    caminho = zipar(tmp_path, [registro(1), registro(2, tp_compra="JUDICIAL", **{campo: valor})])
    with pytest.raises(bps.BpsInvalido, match=f"^2026.csv, linha 3: {campo} não é ") as erro:
        m24.ler_brutos({2026: caminho}, Pessoas())
    rastro = "".join(traceback.format_exception(erro.value))
    assert valor not in rastro and limpo(rastro)


def test_cpf_sem_pontuacao_nao_passa_por_codigo_de_material(tmp_path):
    with pytest.raises(bps.BpsInvalido, match="co_catmat não é um código de material") as erro:
        m24.ler_brutos({2026: zipar(tmp_path, [registro(tp_compra="JUDICIAL", co_catmat=CPF)])}, Pessoas())
    assert limpo(str(erro.value))


# ---------- planilhas ----------

TITULOS = ["CNPJ Instituição", "Código BR", "CNPJ\xa0Fornecedor", "Compra", "Qtd Itens Comprados", " Preço Unitário"]


def _planilha(pasta: Path, linhas: list[list[str]]) -> Path:
    celula = lambda letra, numero, valor: f'<c r="{letra}{numero}" t="inlineStr"><is><t>{valor}</t></is></c>'
    corpo = "".join(f'<row r="{numero}">{"".join(celula("ABCDEF"[i], numero, valor) for i, valor in enumerate(linha))}</row>'
                    for numero, linha in enumerate(linhas, 1))
    principal = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    caminho = pasta / "planilha.xlsx"
    with zipfile.ZipFile(caminho, "w") as pacote:
        pacote.writestr("xl/workbook.xml", f'<workbook xmlns="{principal}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                                           '<sheets><sheet name="2026" r:id="a"/></sheets></workbook>')
        pacote.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                                      '<Relationship Id="a" Target="worksheets/sheet1.xml"/></Relationships>')
        pacote.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{principal}"><sheetData>{corpo}</sheetData></worksheet>')
    return caminho


def test_planilha_repete_linhas_que_o_csv_nao_tem(tmp_path):
    dia = str((date(2026, 3, 10) - date(1899, 12, 30)).days)
    igual = [INDUSTRIA.lstrip("0"), "BR0268856", DISTRIBUIDORA, dia, "7500", "0.06"]
    caminho = _planilha(tmp_path, [["ATENÇÃO"], TITULOS, igual, igual, [*igual[:4], "1", "0.06"]])
    brutos, _, _ = m24.ler_brutos({2026: zipar(tmp_path, [registro(1), registro(2, qt_medicamento="9", vl_preco_total="0.54")])}, Pessoas())
    assert m24.conferir_planilhas([caminho], brutos) == {"2026": {
        "linhas_na_planilha": 3, "repetidas_na_planilha": 1, "parcela_repetida": 0.3333, "linhas_no_csv": 2, "repetidas_no_csv": 0,
        "distintas_nas_duas": 1, "parcela_das_distintas_da_planilha_no_csv": 0.5, "distintas_so_no_csv": 1}}
    with pytest.raises(MedicaoParada, match="colunas esperadas"):
        list(m24.ler_planilha(_planilha(tmp_path, [["ATENÇÃO"]])))


@pytest.mark.parametrize("coluna, campo", [(1, "Código BR"), (3, "Compra"), (4, "Qtd Itens Comprados"), (5, "Preço Unitário")])
@pytest.mark.parametrize("valor", ["111.222.333" + "-44", f"{CPF} {NOMES_SECRETOS['pf']}"])
def test_numero_invalido_na_planilha_para_sem_mostrar_o_conteudo(tmp_path, coluna, campo, valor):
    linha = [INDUSTRIA, "BR0268856", DISTRIBUIDORA, "46000", "7500", "0.06"]
    linha[coluna] = valor
    with pytest.raises(MedicaoParada, match=f"^planilha.xlsx, linha 2: {campo} não é") as erro:
        list(m24.ler_planilha(_planilha(tmp_path, [TITULOS, linha])))
    rastro = "".join(traceback.format_exception(erro.value))
    assert valor not in rastro and limpo(rastro)


# ---------- catálogo, CMED e Compras.gov.br ----------

def test_catalogo(tmp_path):
    brutos, _, codigos = m24.ler_brutos({2026: zipar(tmp_path, [registro(1), registro(2), registro(3, co_catmat="300000", co_pdm="")])}, Pessoas())
    dados = m24.comparar_catalogo(brutos, codigos, {268856: (6505, "x", "Losartana Potássica , Dosagem:50 mg")}, [{"codigoPdm": 8001}])
    assert (dados["registros"], dados["codigos_distintos"], dados["registros_com_pdm_que_existe_no_catalogo"], dados["registros_com_esses_codigos"],
            dados["com_descricao_igual_nas_duas_fontes"], dados["registros_com_codigo_de_seis_algarismos"]) == (3, 2, 2, 2, 1, 3)


@pytest.mark.parametrize("ordem", [(1, 2, 3), (3, 2, 1)])
def test_pdm_vazio_numa_linha_nao_apaga_o_das_outras(tmp_path, ordem):
    linhas = {1: registro(1, co_pdm="", no_pdm=""), 2: registro(2), 3: registro(3)}
    brutos, _, codigos = m24.ler_brutos({2026: zipar(tmp_path, [linhas[numero] for numero in ordem])}, Pessoas())
    assert codigos[268856][1:] == ("8001", "LOSARTANA POTÁSSICA")
    assert m24.comparar_catalogo(brutos, codigos, {}, [{"codigoPdm": 8001}])["registros_com_pdm_que_existe_no_catalogo"] == 2


def apresentacao(registro_anvisa, embalagem="50 MG COM REV CT BL AL PLAS X 30", regime=ref.REGULADO, maior=6.0) -> ref.Apresentacao:
    precos = tuple(3.0 if aliquota == "0%" else maior for aliquota in ref.ALIQUOTAS)
    return ref.Apresentacao(("LOSARTANA POTÁSSICA",), "X", embalagem, "1" * 15, registro_anvisa, (), None, regime, False, False, False, False, None,
                            precos, precos)


def test_ponte_com_a_cmed_pelo_registro(tmp_path):
    anvisa = [str(numero) * 13 for numero in range(1, 5)]
    lista = ref.ListaDaCmed(date(2026, 12, 24), (apresentacao(anvisa[0]), apresentacao(anvisa[1], "50 MG/ML SOL INJ CT AMP X 1 ML"),
                                                 apresentacao(anvisa[2], regime=ref.LIBERADO)))
    preco = {"vl_preco_unitario": "0.15", "vl_preco_total": "1125.0"}
    precos = ler(tmp_path, registro(1, registro_anvisa=anvisa[0], **preco), registro(2, registro_anvisa=anvisa[0], vl_preco_unitario="2", vl_preco_total="15000"),
                 registro(3, registro_anvisa=anvisa[1]), registro(4, registro_anvisa=anvisa[2]), registro(5, registro_anvisa=anvisa[3]),
                 registro(6, registro_anvisa=""), registro(7, registro_anvisa=anvisa[0], **AMPOLA))
    dados = m24.comparar_com_a_cmed(precos, {268856: ("", "", "LOSARTANA POTÁSSICA")}, lista)
    assert dados["por_ano"] == {"2026": {"registros": 7, "com_registro_da_anvisa": 6, "na_lista_da_cmed": 5}}
    assert (dados["comparados"], dados["sem_quantidade_clara_na_embalagem"], dados["sem_limite_por_ser_liberado"], dados["em_outra_unidade"],
            dados["com_a_mesma_substancia_no_catalogo"]) == (2, 1, 1, 1, 5)
    menor, maior = (dados["preco_sobre_o_limite"][f"ICMS {aliquota}"] for aliquota in m24.ALIQUOTAS)
    assert (menor["razao"]["minimo"], menor["razao"]["maximo"], menor["parcela_acima_de_1"], menor["de_10_vezes_ou_mais"]) == (1.5, 20.0, 1.0, 1)
    assert (maior["razao"]["minimo"], maior["parcela_acima_de_1"], maior["de_10_vezes_ou_mais"]) == (0.75, 0.5, 1)


def test_registro_repetido_na_cmed_e_ambiguo_e_limite_zero_nao_divide(tmp_path):
    repetido, sem_limite = "1" * 13, "2" * 13
    lista = ref.ListaDaCmed(date(2026, 12, 24), (apresentacao(repetido), apresentacao(repetido, "50 MG COM REV CT BL AL PLAS X 60"),
                                                 apresentacao(sem_limite, maior=0.0)))
    precos = ler(tmp_path, registro(1, registro_anvisa=repetido), registro(2, registro_anvisa=sem_limite))
    dados = m24.comparar_com_a_cmed(precos, {268856: ("", "", "LOSARTANA POTÁSSICA")}, lista)
    assert dados["registros_da_anvisa_repetidos_na_lista"] == 1 and dados["com_apresentacao_na_lista"] == 2
    assert dados["com_registro_em_mais_de_uma_apresentacao"] == dados["sem_limite_positivo_em_toda_aliquota"] == 1
    assert "comparados" not in dados and dados["preco_sobre_o_limite"] == {}


def do_compras(uasg="000100", preco=0.06, quantidade=7500, fornecedor=DISTRIBUIDORA, **campos) -> dict:
    return {"codigoItemCatalogo": 268856, "codigoUasg": uasg, "niFornecedor": fornecedor, "precoUnitario": preco, "quantidade": quantidade,
            "dataCompra": "2026-03-01", "criterioJulgamento": "1", "percentualMaiorDesconto": 0, "nomeUnidadeFornecimento": "Comprimido",
            "capacidadeUnidadeFornecimento": 0, "siglaUnidadeMedida": None, **campos}


def test_compras_que_podem_estar_nas_duas_fontes(tmp_path):
    brutos, _, _ = m24.ler_brutos({2026: zipar(tmp_path, [registro(1), registro(2, cnpj_instituicao=HOSTIL, co_catmat="300000")])}, Pessoas())
    orgaos = {"000100": {INDUSTRIA}, "000200": {DISTRIBUIDORA}}
    registros = [do_compras(), do_compras(quantidade=1), do_compras("000200"), do_compras(preco=9.0), do_compras(fornecedor=HOSTIL),
                 do_compras(codigoItemCatalogo=999999)]
    dados = m24.medir_repeticao(brutos, registros, orgaos)
    assert dados["compradores_por_ano"] == {"2026": {"no_bps": 2, "tambem_no_cadastro_do_compras_gov": 1, "parcela_dos_registros_deles": 0.5}}
    assert dados["registros"] == {
        "registros_do_cache_com_codigo_que_esta_no_bps": 5, "de_comprador_que_tambem_usa_o_bps": 4, "desses_com_o_mesmo_codigo_comprado_no_bps": 4,
        "com_mesmo_codigo_fornecedor_e_preco_no_bps": 3, "e_a_mesma_quantidade": 2, "e_o_mesmo_comprador": 2}
    assert limpo(dados)


def test_medianas_so_com_a_mesma_unidade_e_no_mesmo_periodo(tmp_path):
    precos = ler(tmp_path, *(registro(numero, vl_preco_unitario="0.2", vl_preco_total="1500.0") for numero in range(1, 6)))
    registros = [do_compras(preco=0.1) for _ in range(5)] + [
        do_compras(dataCompra="2020-01-01", preco=9.0), do_compras(dataCompra=None), do_compras(preco=0),
        do_compras(nomeUnidadeFornecimento="Caixa", capacidadeUnidadeFornecimento=30, siglaUnidadeMedida="UN")]
    dados = m24.comparar_medianas(precos, registros, 2024)
    grupo, = dados["grupos"]
    assert (dados["grupos_no_cache_com_codigo_do_bps"], dados["com_a_mesma_unidade"]) == (2, 1)
    assert (grupo["unidade"], grupo["compras_gov"]["n"], grupo["bps"]["n"], grupo["mediana_do_bps_sobre_a_outra"]) == ("COMPRIMIDO", 5, 5, 2.0)


@pytest.mark.parametrize("do_bps,do_cache", [(math.inf, 10.0), (10.0, math.inf), (math.inf, math.inf)])
def test_mediana_ausente_de_um_lado_deixa_a_razao_vazia(tmp_path, do_bps, do_cache):
    precos = [preco._replace(preco=do_bps) for preco in ler(tmp_path, *(registro(numero) for numero in range(1, 6)))]
    grupo, = m24.comparar_medianas(precos, [do_compras(preco=do_cache) for _ in range(5)], 2024)["grupos"]
    assert (grupo["bps"]["mediana"], grupo["compras_gov"]["mediana"]) == tuple(None if v == math.inf else v for v in (do_bps, do_cache))
    assert grupo["mediana_do_bps_sobre_a_outra"] is None
    json.dumps(grupo, allow_nan=False)


def test_variacao_separa_capacidade_e_conta_compras(tmp_path):
    comprimidos = [registro(numero, nu_processo_compra=f"{numero % 12}/2026") for numero in range(1, 25)]
    ampolas = [registro(numero, **AMPOLA) for numero in range(25, 28)]
    dados = m24.medir_variacao(ler(tmp_path, *comprimidos, *ampolas), 2026)
    recentes = dados["ultimos_2_anos"]
    assert (recentes["grupos"], recentes["com_20_precos_de_10_licitacoes"], recentes["passam_na_regra"], recentes["precos_nos_que_passam"]) == (2, 1, 1, 24)
    assert dados["ultimos_2_anos_por_comprador"]["com_20_precos_de_10_licitacoes"] == 0
    assert [(material["unidade"], material["precos"], material["passa_na_regra"]) for material in dados["materiais_com_mais_precos"]] \
        == [("COMPRIMIDO", 24, True), ("AMPOLA 1 ML", 3, False)]


@pytest.mark.parametrize("capacidade,escrita", [
    (1.0, "1"), (0.5, "0.5"), (100.0, "100"), (999999.0, "999999"), (1000000.0, "1000000"), (1200000.0, "1200000"), (1234567.0, "1234567"),
    (1234.5678, "1234.5678"), (0.00001, "0.00001")])
def test_capacidade_sai_inteira_na_unidade_dos_grupos(tmp_path, capacidade, escrita):
    precos = [preco._replace(unidade="FRASCO", capacidade=capacidade, medida="UI") for preco in ler(tmp_path, *(registro(n) for n in range(1, 6)))]
    material, = m24.medir_variacao(precos, 2026)["materiais_com_mais_precos"]
    registros = [do_compras(nomeUnidadeFornecimento="Frasco", capacidadeUnidadeFornecimento=capacidade, siglaUnidadeMedida="UI") for _ in range(5)]
    grupo, = m24.comparar_medianas(precos, registros, 2024)["grupos"]
    assert material["unidade"] == grupo["unidade"] == f"FRASCO {escrita} UI"


# ---------- rede e registro de chamadas ----------

def test_baixar_nao_repete_pedido(tmp_path):
    pedidos = Counter()

    def simples(url, *_, **__):
        pedidos[url] += 1
        return 200, {"content-type": "text/html"}, pagina_do_portal(("PDF", PDF), ("CSV", CSV_DE_2026)).encode()

    def em_fluxo(url, *_):
        pedidos[url] += 1
        return 200, {}, iter([b"corpo"]), lambda: None

    coletor = Coletor(pasta_cache=tmp_path / "cache", transporte=simples, transporte_em_fluxo=em_fluxo, dormir=lambda _: None)
    for _ in range(2):
        m24.baixar(tmp_path / "bps", coletor)
    esperados = {m24.CONJUNTO, PDF, CSV_DE_2026, *m24.PAGINAS.values(), *m24.DOCUMENTOS.values(), *m24.PLANILHAS.values()}
    assert set(pedidos) == esperados and set(pedidos.values()) == {1} and all(url.startswith("https://") for url in pedidos)
    contas = m24.pedidos_desta_medicao(coletor, esperados)
    assert contas["total"] == len(esperados) and contas["de_exploracao"] == 0
    with pytest.raises(MedicaoParada, match="1 pedidos"):
        m24.pedidos_desta_medicao(coletor, esperados | {"https://www.gov.br/outro"})


def test_pedido_de_antes_da_medicao_nao_conta(tmp_path):
    linhas = [{"quando": quando, "dominio": "www.gov.br", "url": url, "status": 200}
              for quando, url in (("2026-11-13T22:36:17Z", m24.BASES), ("2026-12-25T21:08:44Z", m24.BASES), ("2026-12-25T21:08:57Z", m24.EXPLORACAO[0]),
                                  ("2026-12-25T21:09:00Z", "https://www.gov.br/outra"))]
    (tmp_path / "_registro.jsonl").write_text("\n".join(map(json.dumps, linhas)), encoding="utf-8")
    contas = m24.pedidos_desta_medicao(SimpleNamespace(pasta=tmp_path), {m24.BASES})
    assert contas == {"total": 2, "de_exploracao": 1, "por_dominio_e_status": {"www.gov.br": {"200": 2}}}


def test_medir_sem_os_arquivos_para_sem_gravar(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(m24, "REFERENCIAS", tmp_path)
    monkeypatch.setattr(m24, "gravar", lambda *_: pytest.fail("não podia gravar"))
    assert m24.main(["medir", "--pasta", str(tmp_path)]) == 1
    assert "CMED" in capsys.readouterr().err


# ---------- resultado versionado ----------

@pytest.fixture(scope="module")
def resultado() -> dict:
    return json.loads(RESULTADO.read_text(encoding="utf-8"))


def test_resultado_fecha_as_contas(resultado):
    contagem = resultado["leitura_do_modulo"]["contagem"]
    assert contagem[bps.REGISTROS] == contagem[bps.ACEITOS] + sum(contagem[motivo] for motivo in bps.MOTIVOS)
    assert contagem[bps.REGISTROS] == sum(ano["registros"] for ano in resultado["por_ano"].values()) == resultado["catalogo"]["registros"]
    assert contagem[bps.POR_ORDEM_JUDICIAL] <= resultado["privacidade"]["compras_judiciais"]
    assert sum(ano["registros"] for ano in resultado["cmed"]["por_ano"].values()) == contagem[bps.ACEITOS]
    for ano in resultado["planilhas_do_gov_br"].values():
        assert ano["distintas_nas_duas"] + ano["distintas_so_no_csv"] + ano["repetidas_no_csv"] == ano["linhas_no_csv"]
    assert resultado["csv"]["colunas"] == list(bps.COLUNAS)


def test_resultado_so_cita_enderecos_do_catalogo_e_nenhum_documento(resultado):
    catalogo = Coletor(carregar_catalogo())
    for arquivo in resultado["arquivos"].values():
        catalogo.dominio_de(arquivo["url"])
    bruto = RESULTADO.read_bytes()
    sem_resumos = re.sub(r'"sha256": "[0-9a-f]{64}"', "", bruto.decode("utf-8"))
    assert b"\r" not in bruto
    assert not re.search(r"(?<![0-9])[0-9]{14}(?![0-9])|[0-9]{2}\.[0-9]{3}\.[0-9]{3}/[0-9]{4}-[0-9]{2}", sem_resumos)
    assert not bps._CPF.search(sem_resumos)
