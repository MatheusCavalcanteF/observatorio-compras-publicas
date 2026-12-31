"""Contrato de dados, chave única e as duas marcas, com registros fictícios. Sem rede e sem cache."""
from itertools import permutations

import pytest

from investigacao.m05_precos import MAIOR_DESCONTO, NAO_CONFIRMADO, PRECO_UNITARIO, CriterioDesconhecido
from observatorio import exportar, precos
from tests import ficticio
from tests.ficticio import registro


def linhas_de(registros: list[dict]) -> list[dict]:
    return precos.tratar(precos.juntar([registros])["registros"])


def grupo(quantos: int = 30, **campos) -> list[dict]:
    """Preços de 10 a 14, com mediana 12 em grupos de tamanho múltiplo de 5."""
    return [registro(chave, **campos) for chave in range(1, quantos + 1)]


def marcada(linhas: list[dict], chave: int) -> dict:
    return next(linha for linha in linhas if linha["registro"] == chave)


# ---------- normalização ----------

def test_compra_guarda_o_zero_a_esquerda_que_o_campo_numerico_perde():
    linha = precos.normalizar(registro(1))
    assert linha["compra"] == "07001405900422025" and linha["item"] == "0700140590042202500001"
    assert linha["uasg"] == "070014"
    assert isinstance(linha["compra"], str) and len(linha["compra"]) == 17


def test_linha_tem_todas_as_colunas_do_esquema():
    linha = precos.normalizar(registro(1))
    das_marcas = {"valor_atipico", "unidade_a_conferir"}
    do_fornecedor = {"fornecedor_classe", "fornecedor_documento", "fornecedor_nome"}
    assert set(precos.COLUNAS) - set(linha) == das_marcas | do_fornecedor
    tratada = linhas_de([registro(1)])[0]
    assert set(precos.COLUNAS) - set(tratada) == do_fornecedor  # só o mascaramento as preenche
    assert (linha["registro"], linha["codigo"], linha["pdm"], linha["classe"]) == (1, 100, "500", 7510)
    assert (linha["preco"], linha["quantidade"], linha["unidade"]) == (11.0, 100.0, "CX 50 UN")
    assert (linha["uf"], linha["municipio"], linha["orgao"], linha["esfera"], linha["poder"]) == ("PA", 1501402, 26000, "F", "E")
    assert (linha["data"], linha["marca"], linha["criterio"]) == ("2026-02-15", "MARCA EXEMPLO", PRECO_UNITARIO)


@pytest.mark.parametrize("campo,valor", [
    ("idCompraItem", "700140590042202500001"), ("idCompraItem", 700140590042202500001), ("idCompraItem", None),
    ("idCompraItem", "0700140590042202500001\n"), ("codigoPdm", None), ("codigoPdm", "../x"), ("codigoItemCatalogo", "100"),
    ("codigoItemCatalogo", True), ("codigoClasse", None), ("precoUnitario", "10,00"), ("precoUnitario", float("nan")),
    ("precoUnitario", float("inf")), ("quantidade", "1"), ("dataCompra", "15/01/2026"), ("dataCompra", "2026-02-30"),
    ("quantidade", -1), ("precoUnitario", -0.01), ("capacidadeUnidadeFornecimento", -1), ("estado", "XX"),
    ("estado", "ZZ"), ("dataCompra", "2026-01-15T"), ("dataCompra", "2026-01-15Tinválido"),
    ("dataCompra", "2026-01-15T23:01:00-03:99"), ("dataCompra", "2026-01-15T24:00:00"),
    ("dataCompra", "20260115"), ("dataCompra", "2026-01-155"), ("estado", "Pará"), ("marca", 7), ("codigoMunicipio", -1),
])
def test_registro_fora_do_contrato_interrompe(campo, valor):
    with pytest.raises(precos.ContratoInvalido, match=campo):
        precos.normalizar(registro(1, **{campo: valor}))


ESTOURADO = {"idCompraItem": "070014059004220250000*", "idCompra": 7001405900422025, "numeroItemCompra": 460395}


def test_item_com_numero_acima_de_99999_entra_com_a_compra_certa():
    """O número do item tem cinco posições no identificador. Quando não cabe, a fonte escreve 0000* no lugar dele."""
    linha = precos.normalizar(registro(1, **ESTOURADO))
    assert (linha["item"], linha["compra"]) == ("070014059004220250000*", "07001405900422025")
    assert precos.normalizar(registro(1, **{**ESTOURADO, "numeroItemCompra": 100000}))["compra"] == "07001405900422025"


@pytest.mark.parametrize("campos", [
    {"numeroItemCompra": 99999}, {"numeroItemCompra": None}, {"numeroItemCompra": "460395"}, {"numeroItemCompra": True},
    {"idCompra": 7001405900422026}, {"idCompra": None}, {"idCompra": "07001405900422025"},
    {"idCompraItem": "070014059004220250001*"}, {"idCompraItem": "07001405900422025*****"}, {"idCompraItem": "070014059004220250000*\n"},
    {"idCompraItem": "07001405900422025000*"}, {"idCompraItem": "07001405900422025000**"},
])
def test_asterisco_no_item_so_vale_quando_os_outros_campos_confirmam_o_estouro(campos):
    with pytest.raises(precos.ContratoInvalido, match="idCompraItem"):
        precos.normalizar(registro(1, **{**ESTOURADO, **campos}))


def test_asterisco_sem_o_numero_do_item_e_recusado():
    with pytest.raises(precos.ContratoInvalido, match="idCompraItem"):
        precos.normalizar(registro(1, idCompraItem=ESTOURADO["idCompraItem"]))


@pytest.mark.parametrize("valor", [None, 0.0, 1.5])
def test_zero_e_ausencia_nao_se_confundem(valor):
    linha = precos.normalizar(registro(1, precoUnitario=valor, quantidade=valor, capacidadeUnidadeFornecimento=valor,
                                        codigoUasg="000123", estado=None, dataCompra=None))
    assert linha["preco"] == linha["quantidade"] == linha["capacidade"] == valor
    assert linha["uasg"] == "000123" and linha["uf"] is None and linha["data"] is None


def test_unidade_da_linha_traz_a_capacidade_inteira():
    linhas = [precos.normalizar(registro(chave, siglaUnidadeFornecimento="FR", capacidadeUnidadeFornecimento=capacidade, siglaUnidadeMedida="UI"))
              for chave, capacidade in enumerate((1200000.0, 1234567.0, 1234568.0), 1)]
    assert [(linha["unidade"], linha["capacidade"]) for linha in linhas] == [
        ("FR 1200000 UI", 1200000.0), ("FR 1234567 UI", 1234567.0), ("FR 1234568 UI", 1234568.0)]


@pytest.mark.parametrize("hora", ["", "T10:00", "T02:00:00.000Z", "T23:59:59.9999999-03:00"])
def test_dia_da_compra_e_o_da_fonte(hora):
    linha = precos.normalizar(registro(1, dataCompra="2024-02-29" + hora, estado="DF"))
    assert linha["data"] == "2024-02-29" and linha["uf"] == "DF"


def test_orgao_no_exterior_e_aceito():
    """Um em 10.398 registros da medição de 27/12/2026. Recusá-lo pararia a geração inteira."""
    assert precos.normalizar(registro(1, estado="EX"))["uf"] == "EX"


def test_mensagem_de_erro_nao_traz_o_conteudo():
    with pytest.raises(precos.ContratoInvalido) as erro:
        precos.normalizar(registro(1, estado=ficticio.CPF))
    assert ficticio.CPF not in str(erro.value) and "Registro 1" in str(erro.value)


@pytest.mark.parametrize("codigo", ["9", "Z", "preço unitário"])
def test_criterio_desconhecido_interrompe_o_tratamento(codigo):
    with pytest.raises(CriterioDesconhecido):
        linhas_de(grupo(3) + [registro(4, criterioJulgamento=codigo)])
    assert issubclass(CriterioDesconhecido, ValueError)


def test_criterio_conhecido_vira_uma_das_tres_classes():
    linhas = linhas_de([registro(1), registro(2, criterioJulgamento="D"), registro(3, criterioJulgamento="0"),
                        registro(4, percentualMaiorDesconto=5.0)])
    assert [linha["criterio"] for linha in sorted(linhas, key=lambda linha: linha["registro"])] == [
        PRECO_UNITARIO, MAIOR_DESCONTO, NAO_CONFIRMADO, MAIOR_DESCONTO]


# ---------- chave única ----------

def test_deduplica_pela_chave_e_mantem_os_fornecedores_do_mesmo_item():
    item = registro(1)["idCompraItem"]
    a, b = registro(1), registro(2, idCompraItem=item, niFornecedor=ficticio.INDUSTRIA)
    juncao = precos.juntar([[a, b], [dict(a)]])
    assert set(juncao["registros"]) == {1, 2}
    assert (juncao["linhas"], juncao["repetidas"], juncao["substituidas"]) == (3, 1, 0)
    linhas = precos.tratar(juncao["registros"])
    assert [linha["item"] for linha in linhas] == [item, item] and {linha["registro"] for linha in linhas} == {1, 2}


@pytest.mark.parametrize("invertido", [False, True])
def test_mesma_chave_com_outro_conteudo_fica_com_a_versao_mais_nova(invertido):
    velha = registro(1, precoUnitario=5.0)
    nova = registro(1, precoUnitario=6.0, dataHoraAtualizacaoItem="2026-10-02T00:00:00")
    juncao = precos.juntar([[nova, velha] if invertido else [velha, nova]])
    assert juncao["registros"][1]["precoUnitario"] == 6.0 and juncao["substituidas"] == 1


@pytest.mark.parametrize("atualizacao", ["2026-10-01T00:00:00", None])
def test_mesma_chave_sem_data_que_desempate_interrompe(atualizacao):
    with pytest.raises(precos.ContratoInvalido, match="dois conteúdos"):
        precos.juntar([[registro(1), registro(1, precoUnitario=6.0, dataHoraAtualizacaoItem=atualizacao)]])


def _versao(hora, preco):
    return registro(1, precoUnitario=preco, dataHoraAtualizacaoItem=hora)


def test_instante_em_utc_decide_em_todas_as_ordens():
    nova = _versao("2026-10-01T10:00:00-03:00", 10.0)
    outras = [_versao("2026-10-01T12:00:00Z", 12.0), _versao("2026-10-02T01:00:00+14:00", 11.0)]
    for ordem in permutations([nova, *outras]):
        assert precos.juntar([[r] for r in ordem]) == {
            "registros": {1: nova}, "linhas": 3, "repetidas": 0, "substituidas": 2}


@pytest.mark.parametrize("mais_nova", [True, False])
def test_equivalentes_contam_como_repeticao_em_qualquer_ordem(mais_nova):
    a = _versao("2026-10-01T10:00:00.1-03:00", 10.0)
    b = _versao("2026-10-01T13:00:00.100000000Z", 10.0)
    c = _versao("2026-10-01T13:00:00.100000001+00:00" if mais_nova else "2026-10-01T12:59:59Z", 11.0)
    for ordem in permutations([a, b, c]):
        assert precos.juntar([ordem]) == {
            "registros": {1: c if mais_nova else a}, "linhas": 3, "repetidas": 1, "substituidas": 1}


def test_mesmo_instante_com_conflito_antigo_tambem_para_em_todas_as_ordens():
    serie = [_versao("2026-10-01T13:00:00+00:00", 10.0), _versao("2026-10-01T10:00:00-03:00", 15.0),
             _versao("2026-10-01T14:00:00Z", 20.0)]
    for ordem in permutations(serie):
        with pytest.raises(precos.ContratoInvalido, match="mesmo instante"):
            precos.juntar([ordem[:2], ordem[2:]])


@pytest.mark.parametrize("hora", ["2026-02-30T10:00:00Z", "2026-10-01T25:00", "2026-10-01", "2026-10-01T10:00:00+03:60",
                                  "2026-10-01T10:00:00lixo", "0001-01-01T00:00:00+12:00", "", 123, False])
def test_atualizacao_invalida_recusada_mesmo_sem_repeticao(hora):
    with pytest.raises(precos.ContratoInvalido, match="dataHoraAtualizacaoItem"):
        precos.juntar([[_versao(hora, 10.0)]])


def test_sem_fuso_nao_depende_do_relogio_da_maquina():
    a = _versao("2026-10-01T10:00:00", 10.0)
    b = _versao("2026-10-01T11:00:00Z", 20.0)
    for ordem in permutations([a, b]):
        with pytest.raises(precos.ContratoInvalido, match="horários comparáveis"):
            precos.juntar([ordem])
    b["dataHoraAtualizacaoItem"] = "2026-10-01 11:00:00"
    assert precos.juntar([[a, b]])["registros"][1] == b


@pytest.mark.parametrize("chave", [None, "1", 1.0, True])
def test_sem_chave_inteira_interrompe(chave):
    with pytest.raises(precos.ContratoInvalido, match="idItemCompra"):
        precos.juntar([[{**registro(1), "idItemCompra": chave}]])


def test_ordem_das_linhas_nao_depende_da_ordem_da_coleta():
    registros = ficticio.registros()
    assert linhas_de(registros) == linhas_de(registros[::-1])


# ---------- valor atípico ----------

def test_valor_atipico_usa_o_multiplo_3():
    # Quartis 11 e 13: a regra marca acima de 13 * (13/11)^3 = 21,46 e abaixo de 11 / (13/11)^3 = 6,66.
    # Com o múltiplo 1,5, os limites seriam 16,70 e 8,56.
    base = grupo(100)
    linhas = linhas_de(base + [registro(101, precoUnitario=20.0), registro(102, precoUnitario=7.0),
                               registro(103, precoUnitario=23.0), registro(104, precoUnitario=6.0)])
    assert precos.MULTIPLO == 3
    assert [marcada(linhas, chave)["valor_atipico"] for chave in (101, 102, 103, 104)] == [False, False, True, True]


@pytest.mark.parametrize("quantos,avalia", [(19, False), (20, True)])
def test_regras_valem_com_vinte_precos_de_criterio_confirmado(quantos, avalia):
    extras = [registro(900, criterioJulgamento="D"), registro(901, criterioJulgamento="0"), registro(902, precoUnitario=0.0),
              registro(903, precoUnitario=None), registro(904, siglaUnidadeFornecimento="PC"), registro(905, codigoItemCatalogo=101)]
    linhas = linhas_de(grupo(quantos) + extras)  # nenhum dos extras completa o grupo
    esperado = False if avalia else None
    assert marcada(linhas, 1)["valor_atipico"] is esperado and marcada(linhas, 1)["unidade_a_conferir"] is esperado
    for chave in range(900, 906):
        assert marcada(linhas, chave)["valor_atipico"] is None and marcada(linhas, chave)["unidade_a_conferir"] is None


# ---------- unidade a conferir ----------

@pytest.mark.parametrize("preco,quantidade,capacidade,motivo", [
    (0.24, 5000.0, 50.0, precos.PECA),   # 0,24 vezes 50 dá 12, a mediana
    (0.16, 5000.0, 50.0, precos.PECA),   # 8, a mediana dividida por 1,5
    (0.36, 5000.0, 50.0, precos.PECA),   # 18, a mediana vezes 1,5
    (0.15, 5000.0, 50.0, None),
    (0.37, 5000.0, 50.0, None),
    (0.24, 5000.0, 1.0, None),           # a unidade não é embalagem
    (0.24, 5000.0, 0.0, None),
    (0.24, 5000.0, None, None),
    (6.0, 100.0, 2.0, precos.PECA),      # metade da mediana ainda vale
    (6.1, 100.0, 2.0, None),             # perto demais da mediana para parecer outra unidade
    (120.0, 1.0, 50.0, precos.LOTE),
    (119.9, 1.0, 50.0, None),
    (120.0, 2.0, 50.0, None),            # com quantidade maior que 1 não parece lote
    (120.0, None, 50.0, None),
    (12.0, 1.0, 50.0, None),
])
def test_motivo_da_unidade(preco, quantidade, capacidade, motivo):
    assert precos.motivo_da_unidade(preco, quantidade, capacidade, mediana=12.0) == motivo


def test_unidade_a_conferir_marca_a_peca_e_o_lote():
    linhas = linhas_de(grupo(30) + [registro(31, precoUnitario=0.24), registro(32, precoUnitario=1200.0, quantidade=1.0)])
    assert (marcada(linhas, 31)["unidade_a_conferir"], marcada(linhas, 31)["motivo_da_unidade"]) == (True, precos.PECA)
    assert (marcada(linhas, 32)["unidade_a_conferir"], marcada(linhas, 32)["motivo_da_unidade"]) == (True, precos.LOTE)
    assert marcada(linhas, 1)["unidade_a_conferir"] is False and marcada(linhas, 1)["motivo_da_unidade"] is None


def test_preco_marcado_continua_nas_estatisticas_e_na_tabela(monkeypatch):
    registros = grupo(30) + [registro(31, precoUnitario=0.24), registro(32, precoUnitario=1200.0, quantidade=1.0)]

    def resumo():
        tratados = exportar.tratar(exportar.Carga([registros], "2026-11-13T00:00:00Z", "2026-11-13T00:00:00Z"), ficticio.cadastro())
        return exportar.resumo_do_material("500", tratados.linhas, tratados)["codigos"][0]["unidades"][0]

    com_a_marca = resumo()
    assert com_a_marca["unidades_a_conferir"] == 2 and com_a_marca["valores_atipicos"] == 2
    monkeypatch.setattr(precos, "motivo_da_unidade", lambda *a, **k: None)
    sem_a_marca = resumo()
    assert sem_a_marca["unidades_a_conferir"] == 0
    for parte in ("resumo", "distribuicao", "por_mes", "por_uf", "quem_fornece", "faixa_da_regra"):
        assert com_a_marca[parte] == sem_a_marca[parte]
    assert com_a_marca["resumo"]["precos"] == 32
    assert (com_a_marca["resumo"]["minimo"], com_a_marca["resumo"]["maximo"]) == (0.24, 1200.0)
    todas = exportar.tratar(exportar.Carga([registros], "", ""), ficticio.cadastro()).linhas
    assert {31, 32} <= {linha["registro"] for linha in todas}
