"""Resumo de preços da medição 5 com registros fictícios. Sem rede e sem cache."""
import pytest

from investigacao.m05_precos import (MAIOR_DESCONTO, NAO_CONFIRMADO, PRECO_UNITARIO, CriterioDesconhecido,
                                     classe_do_criterio, descrever, unidade_de)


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


@pytest.mark.parametrize("criterio, desconto, classe", [
    ("V", 0.0, PRECO_UNITARIO), ("1", 0.0, PRECO_UNITARIO),
    # Em código de preço unitário, percentual acima de zero tira a compra das estatísticas.
    ("V", 0.5, MAIOR_DESCONTO), ("1", 0.5, MAIOR_DESCONTO),
    ("D", 0.0, MAIOR_DESCONTO), ("2", 0.0, MAIOR_DESCONTO), ("2", 7.0, MAIOR_DESCONTO),
    # Vazio e "0" continuam não confirmados mesmo com percentual.
    ("0", 0.0, NAO_CONFIRMADO), ("0", 0.5, NAO_CONFIRMADO),
    ("", 0.0, NAO_CONFIRMADO), (" ", 0.5, NAO_CONFIRMADO),
])
def test_classe_do_criterio_por_codigo_e_percentual(criterio, desconto, classe):
    assert classe_do_criterio(registro(1, 5.0, desconto=desconto, criterio=criterio)) == classe


def test_vazio_ou_0_com_percentual_conta_como_nao_confirmado_no_resumo():
    conflitantes = [registro(600, 600.0, desconto=5.0, criterio="0"), registro(601, 600.0, desconto=5.0, criterio=" ")]
    todos = descrever(comuns() + conflitantes)
    assert todos["criterio_nao_confirmado"] == 2 and todos["julgados_por_maior_desconto"] == 0
    assert todos["precos_avaliados_pela_regra"] == 30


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


def embalagem(capacidade, medida="UI") -> dict:
    return {"siglaUnidadeFornecimento": "FR", "capacidadeUnidadeFornecimento": capacidade, "siglaUnidadeMedida": medida}


@pytest.mark.parametrize("capacidade,escrita", [
    (10.0, "10"), (10, "10"), (0.5, "0.5"), (1.0, "1"), (13.5, "13.5"), (100.0, "100"), (500.0, "500"), (100000.0, "100000"),
    (999999.0, "999999"), (1000000.0, "1000000"), (1000001.0, "1000001"), (1200000.0, "1200000"), (1234567.0, "1234567"),
    (1234568, "1234568"), (1234.5678, "1234.5678"), (0.0001, "0.0001"), (0.00001, "0.00001"), (1e22, "1" + "0" * 22)])
def test_capacidade_sai_inteira_e_sem_potencia_de_dez(capacidade, escrita):
    assert unidade_de(embalagem(capacidade)) == f"FR {escrita} UI"
    if capacidade > 1:  # sem a medida, só a capacidade maior que 1 vai no nome
        assert unidade_de(embalagem(capacidade, medida=None)) == f"FR {escrita}"


@pytest.mark.parametrize("menor,maior", [(1234567.0, 1234568.0), (1000000.0, 1000001.0), (1234.567, 1234.568)])
def test_capacidades_diferentes_nao_caem_no_mesmo_grupo(menor, maior):
    registros = [registro(numero, 6.0) | embalagem(capacidade) for numero, capacidade in enumerate((menor, maior) * 5)]
    resumo = descrever(registros)
    assert resumo["unidades_distintas"] == 2 and [unidade["n"] for unidade in resumo["unidades"]] == [5, 5]
