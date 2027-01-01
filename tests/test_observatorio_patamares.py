"""Aviso de preços em dois patamares e de faixa larga, da conta até a página, com registros fictícios."""
import csv
import io
import json

import pytest

from observatorio import exportar, orgaos, precos, site
from tests import ficticio
from tests.ficticio import registro
from tests.test_observatorio_orgaos import ORGAO, cadastro, carga, compras, publicar

UNIDADE = [0.5 + n / 100 for n in range(30)]   # de 0,50 a 0,79
CAIXA = [24 + n / 10 for n in range(10)]       # de 24 a 24,90: a caixa com 48
LARGA = [1.3 ** n for n in range(30)]          # de 1 a 2.000, sem vão


def linhas_de(valores, **campos) -> list[dict]:
    return precos.tratar(precos.juntar([[registro(n, precoUnitario=valor, **campos) for n, valor in enumerate(valores, 1)]])["registros"])


# ---------- a regra ----------

def test_separa_a_unidade_da_caixa_e_diz_quantos_ha_em_cada_patamar():
    esperado = {"corte": 24.0, "baixo": {"precos": 30, "mediana": 0.645}, "alto": {"precos": 10, "mediana": 24.45}}
    assert precos.patamares(UNIDADE + CAIXA) == esperado
    assert precos.patamares((CAIXA + UNIDADE)[::-1]) == esperado
    assert precos.dispersao(UNIDADE + CAIXA) == {"aviso": precos.DOIS_PATAMARES, "patamares": esperado}


@pytest.mark.parametrize("valores, ha", [
    ([1.0] * 15 + [5.0] * 5, True),                # cinco vezes ainda vale
    ([1.0] * 15 + [4.99] * 5, False),
    ([1.0] * 14 + [9.0] * 5, False),               # 19 preços
    ([1.0] * 16 + [9.0] * 4, False),               # só quatro no segundo patamar
    ([1.0] * 63 + [9.0] * 7, True),                # um décimo dos preços
    ([1.0] * 64 + [9.0] * 7, False),
    ([1.0] * 18 + [4.0] * 4 + [16.0] * 18, True),  # um décimo no vão entre os dois
    ([1.0] * 18 + [4.0] * 5 + [16.0] * 18, False),
    ([7.0] * 40, False),
    ([1e-300] * 20 + [1e300] * 20, True),          # a razão não cabe num float
], ids=["cinco-vezes", "menos-de-cinco", "grupo-pequeno", "patamar-pequeno", "um-decimo", "menos-de-um-decimo", "vao", "vao-cheio",
        "um-preco-so", "extremos"])
def test_limites_da_regra(valores, ha):
    assert (precos.patamares(valores) is not None) is ha


def test_preco_extremo_nao_esconde_o_segundo_patamar():
    achado = precos.patamares(UNIDADE * 3 + CAIXA * 3 + [760_000.0])
    assert (achado["baixo"]["precos"], achado["alto"]["precos"], achado["corte"]) == (90, 31, 24.0)


def test_faixa_larga_sem_vao_tem_o_proprio_aviso():
    assert precos.patamares(LARGA) is None
    assert precos.dispersao(LARGA) == {"aviso": precos.FAIXA_LARGA}
    assert precos.dispersao([1, 1, 2, 5, 5]) == {}                                     # cinco vezes ainda não é larga
    assert precos.dispersao([1, 1, 2, 5.01, 5.01]) == {"aviso": precos.FAIXA_LARGA}
    assert precos.dispersao([1, 1, 99, 99]) == precos.dispersao([]) == {}              # sem quartis
    assert orgaos.FAIXA_MAXIMA == precos.FAIXA_MAXIMA


# ---------- a marca em cada preço ----------

def test_marca_o_patamar_com_menos_precos_e_nao_muda_as_outras_marcas():
    linhas = linhas_de(UNIDADE + CAIXA)
    assert {linha["preco"] for linha in linhas if linha["outro_patamar"]} == set(CAIXA)
    assert not any(linha["valor_atipico"] or linha["unidade_a_conferir"] for linha in linhas)
    de_baixo = linhas_de(UNIDADE[:10] + CAIXA * 3)
    assert {linha["preco"] for linha in de_baixo if linha["outro_patamar"]} == set(UNIDADE[:10])
    iguais = linhas_de(UNIDADE[:10] + CAIXA)
    assert {linha["preco"] for linha in iguais if linha["outro_patamar"]} == set(CAIXA)  # no empate, o de cima
    assert {linha["outro_patamar"] for linha in linhas_de(LARGA)} == {False}


def test_marca_nao_se_aplica_a_preco_fora_das_contas_nem_a_grupo_pequeno():
    fora = [registro(900, precoUnitario=24.0, criterioJulgamento="D"), registro(901, precoUnitario=None)]
    registros = [registro(n, precoUnitario=valor) for n, valor in enumerate(UNIDADE + CAIXA, 1)] + fora
    linhas = {linha["registro"]: linha for linha in precos.tratar(precos.juntar([registros])["registros"])}
    assert linhas[900]["outro_patamar"] is linhas[901]["outro_patamar"] is None
    assert {linha["outro_patamar"] for linha in linhas_de(UNIDADE[:10] + CAIXA[:9])} == {None}


# ---------- arquivos e páginas ----------

@pytest.fixture(scope="module")
def rodada(tmp_path_factory):
    registros = compras(ORGAO, 1, UNIDADE + CAIXA, dataCompra="2026-03-01")
    registros += compras(ORGAO, 101, LARGA, codigoItemCatalogo=101)
    registros += compras(ORGAO, 201, UNIDADE, codigoItemCatalogo=102)
    return publicar(tmp_path_factory.mktemp("patamares"), carga(registros), cadastro())


def texto_de(rodada, nome: str) -> str:
    return " ".join((rodada.site / nome).read_text(encoding="utf-8").split())


def unidades(rodada) -> dict[int, dict]:
    material = json.loads((rodada.site / "dados/pdm/500.json").read_text(encoding="utf-8"))
    return {codigo["codigo"]: codigo["unidades"][0] for codigo in material["codigos"]}


def test_json_traz_o_aviso_so_onde_ele_existe(rodada):
    misturado, largo, normal = (unidades(rodada)[codigo] for codigo in (100, 101, 102))
    assert misturado["aviso"] == precos.DOIS_PATAMARES and misturado["patamares"]["alto"] == {"precos": 10, "mediana": 24.45}
    assert largo["aviso"] == precos.FAIXA_LARGA and "patamares" not in largo
    assert "aviso" not in normal and "patamares" not in normal
    marcadas = [compra["preco"] for compra in misturado["compras_recentes"] if compra.get("outro_patamar")]
    assert marcadas and set(marcadas) <= set(CAIXA)
    assert not any("outro_patamar" in compra for compra in normal["compras_recentes"])


def test_csv_traz_a_marca_ao_lado_das_outras(rodada):
    linhas = list(csv.DictReader(io.StringIO((rodada.site / "dados/csv/500.csv").read_text(encoding="utf-8-sig")), delimiter=";"))
    contagem = {codigo: [linha["outro_patamar"] for linha in linhas if linha["codigo"] == codigo] for codigo in ("100", "101")}
    assert (contagem["100"].count("sim"), contagem["100"].count("não")) == (10, 30) and set(contagem["101"]) == {"não"}


def test_pagina_do_material_avisa_no_resumo_no_detalhe_e_na_compra(rodada):
    html = texto_de(rodada, "material/500.html")
    resumo, detalhe = html.split("<h2>Detalhe de cada código e unidade</h2>")
    assert resumo.count('href="../metodologia.html#patamares">dois patamares</a>') == 1
    assert resumo.count('href="../metodologia.html#patamares">faixa larga</a>') == 1
    misturado, largo, normal = detalhe.split('<details class="grupo"')[1:]
    assert ("<strong>Dois patamares de preço:</strong> 30 preços em torno de R$ 0,645 e 10 em torno de R$ 24,45, "
            "38 vezes o primeiro.") in misturado
    assert "outro patamar</a>" in misturado and "Dois patamares" not in largo + normal and "outro patamar" not in largo + normal
    assert "<strong>Faixa larga:</strong>" in largo and "Faixa larga" not in misturado + normal


def test_fornecedor_e_orgao_tambem_avisam(rodada):
    do_fornecedor = texto_de(rodada, f"fornecedor/{ficticio.DISTRIBUIDORA}.html")
    assert do_fornecedor.count(">dois patamares</a>") == 1 and do_fornecedor.count(">faixa larga</a>") == 1
    itens = json.loads((rodada.site / f"dados/fornecedor/{ficticio.DISTRIBUIDORA}.json").read_text(encoding="utf-8"))["itens"]
    assert [item["de_todos"].get("aviso") for item in itens] == [precos.DOIS_PATAMARES, precos.FAIXA_LARGA, None]


def test_metodologia_explica_a_regra_com_os_limites_dela(rodada):
    html = texto_de(rodada, "metodologia.html")
    secao = html.split('<h2 id="patamares">')[1].split("<h2")[0]
    for trecho in ("Dois patamares", "Faixa larga", f"{precos.MINIMO_PARA_REGRA} preços", "5 vezes", "um décimo", "não diz qual dos dois"):
        assert trecho in secao, trecho
    assert precos.PARCELA_DO_PATAMAR == precos.PARCELA_NO_VAO == 0.1  # o “um décimo” do texto


@pytest.mark.parametrize("razao, texto", [(5.0, "5 vezes"), (5.26, "5,3 vezes"), (9.96, "10 vezes"), (42.15, "42 vezes"), (3393.4, "3.393 vezes")])
def test_quantas_vezes(razao, texto):
    assert site._vezes(razao) == texto


def test_parquet_publico_continua_com_as_mesmas_colunas():
    assert "outro_patamar" not in precos.COLUNAS and "outro_patamar" in exportar.COLUNAS_DO_CSV
