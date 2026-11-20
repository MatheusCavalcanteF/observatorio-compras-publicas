"""Resumo de preços da medição 5 com registros fictícios. Sem rede e sem cache."""
from investigacao.m05_precos import descrever


def registro(numero: int, preco: float, desconto: float = 0.0) -> dict:
    return {"idCompraItem": f"{numero:022d}", "precoUnitario": preco, "siglaUnidadeFornecimento": "L",
            "capacidadeUnidadeFornecimento": 0, "siglaUnidadeMedida": "", "percentualMaiorDesconto": desconto,
            "dataCompra": "2026-01-15", "niFornecedor": "11222333000181", "nomeFornecedor": "DISTRIBUIDORA EXEMPLO LTDA"}


def test_maior_desconto_fica_fora_dos_quartis_e_da_regra():
    comuns = [registro(numero, 6.0 + numero % 5 * 0.1) for numero in range(30)]
    com_desconto = [registro(100 + numero, 14554400.0, desconto=10.0) for numero in range(3)]
    so_comuns = descrever(comuns)
    todos = descrever(comuns + com_desconto)
    assert todos["unidades"] == so_comuns["unidades"]
    assert todos["valores_atipicos"] == so_comuns["valores_atipicos"] == 0
    assert todos["precos_avaliados_pela_regra"] == 30
    # As contagens que descrevem a fonte incluem todos os registros.
    assert todos["registros_analisados"] == 33 and todos["unidades_distintas"] == 1
    assert todos["com_percentual_de_maior_desconto"] == 3
    assert todos["maior_desconto_fora_da_faixa_dos_demais"] == 3
    assert todos["maior_desconto_maior_preco_unitario"] == 14554400.0


def test_maior_desconto_sem_grupo_comparavel_nao_quebra():
    todos = descrever([registro(numero, 5.0, desconto=3.0) for numero in range(4)])
    assert todos["unidades"] == [] and todos["valores_atipicos"] == 0
    assert todos["maior_desconto_fora_da_faixa_dos_demais"] == 0
