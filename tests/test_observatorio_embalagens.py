"""Embalagem que não diz quanto cabe nela: fica fora das estatísticas e continua em todo o resto. Registros fictícios, sem rede."""
import csv
import io
import json

import pytest

from observatorio import orgaos, precos
from tests import ficticio
from tests.ficticio import DISTRIBUIDORA, registro
from tests.test_observatorio_acervo import A, B, REGISTROS_DE_B, cadastro, carga, publicar

ORGAOS = [str(300001 + i) for i in range(6)]


def unidade(sigla, capacidade, medida) -> dict:
    return {"siglaUnidadeFornecimento": sigla, "capacidadeUnidadeFornecimento": capacidade, "siglaUnidadeMedida": medida}


def seis_orgaos(do_primeiro: dict, dos_outros: dict) -> list[dict]:
    """Vinte compras por órgão. O primeiro paga 50 e os outros, 10: o preço de caixas de 50 e de 10 peças a R$ 1 cada."""
    return [registro(1 + 20 * i + j, codigoUasg=uasg, nomeUasg=f"UNIDADE {uasg}", precoUnitario=10.0 if i else 50.0, **(dos_outros if i else do_primeiro))
            for i, uasg in enumerate(ORGAOS) for j in range(20)]


def ler(rodada, caminho: str) -> dict:
    return json.loads((rodada.site / "dados" / caminho).read_text(encoding="utf-8"))


def html(rodada, caminho: str) -> str:
    return (rodada.site / caminho).read_text(encoding="utf-8")


def unidades_de(rodada) -> list[dict]:
    codigo, = ler(rodada, "pdm/500.json")["codigos"]
    return codigo["unidades"]


# ---------- a regra ----------

@pytest.mark.parametrize("campos,nome,motivo", [
    (("EMB", 0, "KG"), "EMB KG", precos.SEM_CAPACIDADE), (("CX", None, "UN"), "CX UN", precos.SEM_CAPACIDADE),
    (("CX", 50, None), "CX 50", precos.SEM_MEDIDA), (("CX", 10, ""), "CX 10", precos.SEM_MEDIDA),
    (("CX", 50, "UN"), "CX 50 UN", None), (("FR", 0.5, "L"), "FR 0.5 L", None),
    (("UN", 0, None), "UN", None), (("KG", 0, ""), "KG", None), (("G", 0, None), "G", None), (("M3", None, None), "M3", None),
    (("CX", 1, None), "CX", None), (("EMB", 1, "KG"), "EMB 1 KG", None),
    ((None, 0, None), "SEM UNIDADE", None), ((None, 50, None), "SEM UNIDADE", None)])
def test_so_a_embalagem_sem_capacidade_ou_sem_medida_e_ambigua(campos, nome, motivo):
    linha = precos.normalizar(registro(1, **unidade(*campos)))
    assert (linha["unidade"], precos.embalagem_ambigua(linha), precos.comparavel(linha)) == (nome, motivo, motivo is None)


def test_cada_registro_fora_das_estatisticas_tem_um_motivo_so():
    ambigua = unidade("EMB", 0, "KG")
    linhas = [precos.normalizar(registro(n, **ambigua, **campos)) for n, campos in enumerate(
        ({}, {"criterioJulgamento": "D"}, {"precoUnitario": 0.0}, {"criterioJulgamento": "0", "precoUnitario": None}), 1)]
    assert precos.fora_das_estatisticas(linhas) == {
        "critério não confirmado": 1, precos.SEM_CAPACIDADE: 1, "maior desconto": 1, precos.SEM_PRECO: 1}


@pytest.mark.parametrize("campos", [unidade("EMB", 0, "KG"), unidade("CX", 50, None)])
def test_grupo_ambiguo_nao_recebe_marca(campos):
    linhas = precos.tratar({n: registro(n, precoUnitario=9000.0 if n == 1 else 10.0, quantidade=1.0, **campos) for n in range(1, 31)})
    assert {(linha["valor_atipico"], linha["unidade_a_conferir"], linha["motivo_da_unidade"]) for linha in linhas} == {(None, None, None)}


@pytest.mark.parametrize("sigla", ["UN", "KG"])
def test_sigla_sozinha_continua_com_a_regra_de_antes(sigla):
    linhas = precos.tratar({n: registro(n, precoUnitario=9000.0 if n == 1 else 10.0, quantidade=1.0, **unidade(sigla, 0, None)) for n in range(1, 31)})
    marcadas = [linha for linha in linhas if linha["valor_atipico"]]
    assert [(linha["registro"], linha["motivo_da_unidade"]) for linha in marcadas] == [(1, precos.LOTE)]
    assert all(linha["valor_atipico"] is not None for linha in linhas) and precos.fora_das_estatisticas(linhas) == {}


def test_capacidade_que_nao_e_numero_para_no_contrato():
    with pytest.raises(precos.ContratoInvalido, match="capacidadeUnidadeFornecimento"):
        precos.normalizar(registro(1, **unidade("CX", "50", None)))


def test_na_comparacao_entre_orgaos_a_duvida_e_da_unidade():
    linhas = precos.tratar({r["idItemCompra"]: r for r in [*seis_orgaos(unidade("CX", 0, "UN"), unidade("CX", 0, "UN")),
                                                           registro(200, codigoUasg=ORGAOS[0], criterioJulgamento="D", **unidade("CX", 0, "UN"))]})
    for linha in linhas:
        linha.update(fornecedor_classe="não identificado", fornecedor_documento=None, fornecedor_nome=None, marca_omitida=False)
    feita, = orgaos.calcular(linhas, {7510: "2026-11-13T04:14:12Z"})[1][ORGAOS[0]]["comparacoes"]
    assert (feita["registros"], feita["precos"], feita["pares"]) == (21, 0, None)
    assert feita["fora_da_comparacao"] == {"sem_preco_unitario": 1, "unidade_em_duvida": 20}


# ---------- o site inteiro ----------

@pytest.mark.parametrize("de_50,de_10,nomes,motivo", [
    (("CX", 50, "UN"), ("CX", 10, "UN"), ["CX 10 UN", "CX 50 UN"], None),
    (("CX", 50, ""), ("CX", 10, ""), ["CX 10", "CX 50"], precos.SEM_MEDIDA),
    (("CX", 50, None), ("CX", 10, None), ["CX 10", "CX 50"], precos.SEM_MEDIDA),
    (("CX", 0, "UN"), ("CX", 0, "UN"), ["CX UN"], precos.SEM_CAPACIDADE)], ids=["presente", "vazia", "ausente", "zero"])
def test_caixas_de_50_e_de_10_nao_dividem_uma_mediana(tmp_path, de_50, de_10, nomes, motivo):
    rodada = publicar(tmp_path, carga(seis_orgaos(unidade(*de_50), unidade(*de_10)), A), cadastro())
    grupos = {grupo["unidade"]: grupo for grupo in unidades_de(rodada)}
    dele = ficticio.ficha(rodada.tratados, "fornecedor", DISTRIBUIDORA)
    assert sorted(grupos) == nomes and sum(grupo["registros"] for grupo in grupos.values()) == dele["registros"] == 120
    assert all(c["razao"] is None for uasg in ORGAOS for c in ficticio.ficha(rodada.tratados, "orgao", uasg)["comparacoes"])

    # Nenhum registro some, com ou sem motivo.
    linhas = list(csv.DictReader(io.StringIO((rodada.site / "dados/csv/500.csv").read_text(encoding="utf-8-sig")), delimiter=";"))
    conciliacao = ler(rodada, "conciliacao.json")
    assert len(linhas) == conciliacao["registros_gravados"] == 120 and all(linha["fechou"] for linha in conciliacao["por_pdm"])
    paginas = html(rodada, "material/500.html"), html(rodada, f"fornecedor/{DISTRIBUIDORA}.html")
    if motivo is None:
        assert {nome: grupo["resumo"]["mediana"] for nome, grupo in grupos.items()} == {"CX 50 UN": 50.0, "CX 10 UN": 10.0}
        assert dele["precos"] == 120 and dele["fora_das_estatisticas"] == {} and not any("Fora das contas" in pagina for pagina in paginas)
        return
    for grupo in grupos.values():
        assert grupo["fora_das_estatisticas"] == {motivo: grupo["registros"]} and grupo["compras_recentes"]
        assert [grupo[campo] for campo in ("resumo", "faixa_da_regra", "distribuicao", "por_mes", "por_uf", "quem_fornece")] == [
            None, None, None, [], [], None]
    assert (dele["precos"], dele["fora_das_estatisticas"]) == (0, {motivo: 120})
    assert all(item["do_fornecedor"] is None and item["de_todos"] is None and not item["unidade_informada"] for item in dele["itens"])
    assert f"com {motivo}" in paginas[0] and f"Fora das contas acima: 120 com {motivo}" in paginas[1]


def test_mesma_caixa_continua_comparada(tmp_path):
    rodada = publicar(tmp_path, carga([{**r, "precoUnitario": 10.0} for r in seis_orgaos(unidade("CX", 10, "UN"), unidade("CX", 10, "UN"))], A), cadastro())
    grupo, = unidades_de(rodada)
    assert (grupo["resumo"]["precos"], grupo["resumo"]["mediana"], grupo["fora_das_estatisticas"]) == (120, 10.0, {})
    assert [c["razao"] for uasg in ORGAOS for c in ficticio.ficha(rodada.tratados, "orgao", uasg)["comparacoes"]] == [1.0] * 6


def test_a_versao_publicada_volta_com_a_mesma_regra(tmp_path):
    """O Parquet público não tem a capacidade: na leitura, ela vem do complemento. Há fornecedor sem nome nos dois lados da regra."""
    sem_nome = {"niFornecedor": None, "nomeFornecedor": None}
    registros = [*(registro(n, **unidade("CX", 0, "UN"), **(sem_nome if n < 5 else {})) for n in range(1, 11)),
                 *(registro(n, **unidade("CX", 50, None), **(sem_nome if n < 15 else {})) for n in range(11, 21)),
                 *(registro(n, **unidade("UN", 0, None), **(sem_nome if n < 25 else {})) for n in range(21, 31))]
    primeira = publicar(tmp_path / "1", carga(registros, A), cadastro())
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro(), base=primeira.anexos)
    assert unidades_de(segunda) == unidades_de(primeira)
    assert {grupo["unidade"]: grupo["fora_das_estatisticas"] for grupo in unidades_de(segunda)} == {
        "CX UN": {precos.SEM_CAPACIDADE: 10}, "CX 50": {precos.SEM_MEDIDA: 10}, "UN": {}}
