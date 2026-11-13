"""Estatísticas de preço usadas nas medições e na prova de conceito.

Regra de valor atípico: dentro de um grupo comparável (mesmo código de catálogo e mesma
unidade de fornecimento), calcula-se o logaritmo de cada preço unitário. Um preço é
"valor atípico" quando seu logaritmo fica abaixo de Q1 - 1,5 x AIQ ou acima de
Q3 + 1,5 x AIQ, em que Q1 e Q3 são os quartis e AIQ é a distância entre eles. O
logaritmo é usado porque preços se espalham por proporção: pagar o dobro e pagar a
metade ficam à mesma distância da mediana. Grupos com menos de MINIMO_PARA_REGRA
preços não recebem marcação.

"Valor atípico" é uma descrição estatística. As causas possíveis incluem erro de
digitação, unidade diferente da informada, especificação diferente dentro do mesmo
código, quantidade comprada, região e data.
"""
from __future__ import annotations

import math

MINIMO_PARA_REGRA = 20
FATOR = 1.5


def quantil(ordenados: list[float], fracao: float) -> float:
    """Quantil por interpolação linear entre os vizinhos (o mesmo método padrão de planilhas)."""
    if not ordenados:
        raise ValueError("Lista vazia")
    posicao = (len(ordenados) - 1) * fracao
    abaixo = math.floor(posicao)
    acima = min(abaixo + 1, len(ordenados) - 1)
    return ordenados[abaixo] + (ordenados[acima] - ordenados[abaixo]) * (posicao - abaixo)


def resumo(precos: list[float]) -> dict:
    """Quantidade, mínimo, quartis e máximo dos preços positivos."""
    validos = sorted(preco for preco in precos if preco is not None and preco > 0)
    if not validos:
        return {"n": 0}
    return {
        "n": len(validos),
        "minimo": validos[0],
        "q1": quantil(validos, 0.25),
        "mediana": quantil(validos, 0.5),
        "q3": quantil(validos, 0.75),
        "maximo": validos[-1],
        "razao_max_min": validos[-1] / validos[0],
        "razao_q3_q1": quantil(validos, 0.75) / quantil(validos, 0.25),
    }


def limites_de_valor_atipico(precos: list[float], fator: float = FATOR) -> tuple[float, float] | None:
    """Faixa de preços fora da qual um valor é atípico, ou None se o grupo é pequeno demais."""
    validos = sorted(preco for preco in precos if preco is not None and preco > 0)
    if len(validos) < MINIMO_PARA_REGRA:
        return None
    logaritmos = [math.log(preco) for preco in validos]
    q1, q3 = quantil(logaritmos, 0.25), quantil(logaritmos, 0.75)
    aiq = q3 - q1
    return math.exp(q1 - fator * aiq), math.exp(q3 + fator * aiq)


def e_valor_atipico(preco: float, limites: tuple[float, float] | None) -> bool:
    if limites is None or preco is None or preco <= 0:
        return False
    return preco < limites[0] or preco > limites[1]
