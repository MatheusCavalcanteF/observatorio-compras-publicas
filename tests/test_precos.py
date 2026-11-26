"""Resumo de preços da medição 5 com registros fictícios. Sem rede e sem cache."""
import pytest

from investigacao.m05_precos import (MAIOR_DESCONTO, NAO_CONFIRMADO, PRECO_UNITARIO, CriterioDesconhecido,
                                     classe_do_criterio, descrever)


def registro(numero: int, preco: float, desconto: float = 0.0, criterio="1") -> dict:
    base = {"idCompraItem": f"{numero:022d}", "precoUnitario": preco, "siglaUnidadeFornecimento": "L",
            "capacidadeUnidadeFornecimento": 0, "siglaUnidadeMedida": "", "percentualMaiorDesconto": desconto,
            "criterioJulgamento": criterio, "dataCompra": "2026-01-15", "niFornecedor": "11222333000181",
            "nomeFornecedor": "DISTRIBUIDORA EXEMPLO LTDA"}
    if criterio is None:
        del base["criterioJulgamento"]
    return base


def comuns() -> list[dict]:
    return [registro(numero, 6.0 + numero % 5 * 0.1, criterio="V" if numero % 2 else "1") for numero in range(30)]


def test_maior_desconto_fica_fora_dos_quartis_e_da_regra():
    com_desconto = [registro(100 + numero, 14554400.0, desconto=10.0, criterio="D") for numero in range(3)]
    so_comuns = descrever(comuns())
    todos = descrever(comuns() + com_desconto)
    assert todos["unidades"] == so_comuns["unidades"]
    assert todos["valores_atipicos"] == so_comuns["valores_atipicos"] == 0
    assert todos["precos_avaliados_pela_regra"] == 30
    # As contagens que descrevem a fonte incluem todos os registros.
    assert todos["registros_analisados"] == 33 and todos["unidades_distintas"] == 1
    assert todos["julgados_por_maior_desconto"] == 3
    assert todos["maior_desconto_fora_da_faixa_dos_demais"] == 3
    assert todos["maior_desconto_maior_preco_unitario"] == 14554400.0


def test_criterio_2_com_percentual_zero_conta_como_maior_desconto():
    # Na fonte, o código "2" vem com percentual zero: o percentual sozinho deixaria a compra entrar.
    dois = [registro(200 + numero, 52677.5, desconto=0.0, criterio="2") for numero in range(3)]
    assert {classe_do_criterio(linha) for linha in dois} == {MAIOR_DESCONTO}
    todos = descrever(comuns() + dois)
    assert todos["unidades"] == descrever(comuns())["unidades"]
    assert todos["precos_avaliados_pela_regra"] == 30 and todos["valores_atipicos"] == 0
    assert todos["julgados_por_maior_desconto"] == 3 and todos["criterio_nao_confirmado"] == 0
    assert todos["por_criterio_de_julgamento"] == {"V": 15, "1": 15, "D": 0, "2": 3, "0": 0, "vazio": 0}


def test_percentual_acima_de_zero_vale_como_maior_desconto_qualquer_que_seja_o_codigo():
    assert classe_do_criterio(registro(1, 5.0, desconto=0.5, criterio="1")) == MAIOR_DESCONTO
    assert classe_do_criterio(registro(2, 5.0, desconto=0.5, criterio="0")) == MAIOR_DESCONTO
    assert classe_do_criterio(registro(3, 5.0, criterio="V")) == PRECO_UNITARIO


def test_criterio_nao_confirmado_fica_fora_e_o_efeito_de_excluir_aparece():
    nao_confirmados = ([registro(300 + numero, 600.0, criterio="0") for numero in range(3)]
                       + [registro(310 + numero, 600.0, criterio=" ") for numero in range(2)]
                       + [registro(320, 600.0, criterio="")])
    assert {classe_do_criterio(linha) for linha in nao_confirmados} == {NAO_CONFIRMADO}
    todos = descrever(comuns() + nao_confirmados)
    assert todos["unidades"] == descrever(comuns())["unidades"]
    assert todos["precos_avaliados_pela_regra"] == 30 and todos["valores_atipicos"] == 0
    assert todos["criterio_nao_confirmado"] == 6 and todos["julgados_por_maior_desconto"] == 0
    assert todos["por_criterio_de_julgamento"] == {"V": 15, "1": 15, "D": 0, "2": 0, "0": 3, "vazio": 3}
    # Com elas dentro, os seis preços cem vezes maiores seriam marcados.
    efeito = todos["se_incluir_criterio_nao_confirmado"]
    assert efeito["precos_avaliados_pela_regra"] == 36 and efeito["valores_atipicos"] == 6
    assert efeito["maior_grupo"]["unidade"] == "L" and efeito["maior_grupo"]["n"] == 36


@pytest.mark.parametrize("valor", ["X", "d", "3", None, 2])
def test_criterio_fora_da_lista_interrompe_com_erro_claro(valor):
    estranho = registro(400, 6.0, criterio="1")
    estranho["criterioJulgamento"] = valor
    with pytest.raises(CriterioDesconhecido, match="não está na lista conhecida"):
        descrever(comuns() + [estranho])


def test_criterio_ausente_tambem_interrompe():
    with pytest.raises(CriterioDesconhecido, match=r"criterioJulgamento None no item '0+500'"):
        descrever(comuns() + [registro(500, 6.0, criterio=None)])


def test_maior_desconto_sem_grupo_comparavel_nao_quebra():
    todos = descrever([registro(numero, 5.0, desconto=3.0, criterio="D") for numero in range(4)])
    assert todos["unidades"] == [] and todos["valores_atipicos"] == 0
    assert todos["maior_desconto_fora_da_faixa_dos_demais"] == 0
    assert todos["se_incluir_criterio_nao_confirmado"]["maior_grupo"] is None
