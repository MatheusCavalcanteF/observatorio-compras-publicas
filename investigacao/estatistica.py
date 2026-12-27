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
from bisect import bisect_right

MINIMO_PARA_REGRA = 20
FATOR = 1.5


def em_ordem(razoes: list[float | None]) -> list[float | None]:
    """Da menor para a maior. A razão que não cabe num float, None ou infinita, é maior que todas: vai para o fim, como None."""
    cabem = [razao for razao in razoes if razao is not None and math.isfinite(razao)]
    return sorted(cabem) + [None] * (len(razoes) - len(cabem))


def arredondar(valor: float | None, casas: int) -> float | None:
    return None if valor is None else round(valor, casas)


def quantil(ordenados: list[float | None], fracao: float) -> float | None:
    """Quantil por interpolação linear entre os vizinhos (o mesmo método padrão de planilhas).

    Com None no fim da lista (`em_ordem`), o quantil que depende de um deles também é None.
    """
    if not ordenados:
        raise ValueError("Lista vazia")
    posicao = (len(ordenados) - 1) * fracao
    abaixo = math.floor(posicao)
    acima = min(abaixo + 1, len(ordenados) - 1)
    if ordenados[acima] is None:
        return ordenados[abaixo] if posicao == abaixo else None
    return ordenados[abaixo] + (ordenados[acima] - ordenados[abaixo]) * (posicao - abaixo)


def preco_valido(preco) -> bool:
    """Número finito acima de zero. Vazio, zero, negativo, infinito, NaN e booleano ficam fora das contas e da regra."""
    return preco is not None and not isinstance(preco, bool) and math.isfinite(preco) and preco > 0


def razao_finita(numerador: float | None, denominador: float | None) -> float | None:
    """Uma razão entre preços muito distantes pode passar do maior float. Infinito não é a razão: fica None, como a de um
    valor que falta."""
    if numerador is None or denominador is None:
        return None
    razao = numerador / denominador if denominador else math.inf
    return razao if math.isfinite(razao) else None


def resumo(precos: list[float]) -> dict:
    """Quantidade, mínimo, quartis e máximo dos preços positivos. Uma razão que não cabe num float fica None."""
    validos = sorted(preco for preco in precos if preco_valido(preco))
    if not validos:
        return {"n": 0}
    return {
        "n": len(validos),
        "minimo": validos[0],
        "q1": quantil(validos, 0.25),
        "mediana": quantil(validos, 0.5),
        "q3": quantil(validos, 0.75),
        "maximo": validos[-1],
        "razao_max_min": razao_finita(validos[-1], validos[0]),
        "razao_q3_q1": razao_finita(quantil(validos, 0.75), quantil(validos, 0.25)),
    }


def _em_reais(logaritmo: float) -> float | None:
    """O preço de um logaritmo, ou None se ele passa do maior float ou fica abaixo do menor."""
    try:
        return math.exp(logaritmo) or None
    except OverflowError:
        return None


class LimitesDeValorAtipico(tuple):
    """A faixa da regra: (inferior, superior) em reais, para mostrar, e `em_log`, que é o que decide.

    A volta do logaritmo a reais perde o último algarismo: exp(log(10)) dá 10,000000000000002. Com os quartis
    coincidentes isso basta para deixar fora da faixa o próprio preço que a definiu.

    Num grupo muito espalhado o limite em reais pode não caber num float. Ele é None, porque zero e infinito não são o
    limite, e nenhum preço fica além dele.
    """

    em_log: tuple[float, float]

    def __new__(cls, inferior: float, superior: float):
        limites = super().__new__(cls, (_em_reais(inferior), _em_reais(superior)))
        limites.em_log = (inferior, superior)
        return limites

    def __getnewargs__(self) -> tuple[float, float]:
        """O que `copy` e `pickle` passam a `__new__`: os logaritmos, e não os reais."""
        return self.em_log


def limites_de_valor_atipico(precos: list[float], fator: float = FATOR) -> LimitesDeValorAtipico | None:
    """Faixa de preços fora da qual um valor é atípico, ou None se o grupo é pequeno demais."""
    validos = sorted(preco for preco in precos if preco_valido(preco))
    if len(validos) < MINIMO_PARA_REGRA:
        return None
    logaritmos = [math.log(preco) for preco in validos]
    q1, q3 = quantil(logaritmos, 0.25), quantil(logaritmos, 0.75)
    aiq = q3 - q1
    return LimitesDeValorAtipico(q1 - fator * aiq, q3 + fator * aiq)


def e_valor_atipico(preco: float, limites: LimitesDeValorAtipico | tuple[float | None, float | None] | None) -> bool:
    """Compara logaritmo com logaritmo; se `limites` é um par comum, em reais, compara em reais.

    Um preço igual ao limite não é atípico. No par comum, None é um lado sem limite.
    """
    if limites is None or not preco_valido(preco):
        return False
    if isinstance(limites, LimitesDeValorAtipico):
        preco, limites = math.log(preco), limites.em_log
    inferior, superior = limites
    return (inferior is not None and preco < inferior) or (superior is not None and preco > superior)


def extremos_do_eixo(ordenados: list[float], limites: tuple[float | None, float | None] | None) -> tuple[float, float]:
    """De onde a onde vai o eixo do histograma: os limites da regra com folga de duas vezes, sem passar dos preços.

    Sem limites valem os quartis; do lado em que o limite não cabe em reais, vale o preço da ponta.
    """
    inferior, superior = limites or (quantil(ordenados, 0.25), quantil(ordenados, 0.75))
    return (ordenados[0] if inferior is None else max(ordenados[0], inferior / 2),
            ordenados[-1] if superior is None else min(ordenados[-1], superior * 2))


def distancia(valor: float, baixo: float) -> float:
    """Quanto um preço dista de outro em escala de proporção. Pela diferença dos logaritmos se a razão não cabe num float."""
    razao = valor / baixo
    return math.log(razao) if math.isfinite(razao) else math.log(valor) - math.log(baixo)


def limites_das_faixas(baixo: float, alto: float, quantas: int) -> list[float]:
    """Onde cada barra do histograma começa e termina, em reais. As duas pontas são as do eixo, sem conta.

    Quem conta e quem desenha usam esta lista, para o preço estar sempre na faixa que o rótulo diz (`faixa_do_preco`).
    """
    razao = alto / baixo
    if math.isfinite(razao):
        internos = [baixo * razao ** (i / quantas) for i in range(1, quantas)]
    else:
        internos = [math.exp(math.log(baixo) + distancia(alto, baixo) * i / quantas) for i in range(1, quantas)]
    return [baixo, *sorted(min(max(limite, baixo), alto) for limite in internos), alto]


def faixa_do_preco(preco: float, limites: list[float]) -> int:
    """A faixa que começa no preço ou antes dele. O que passa do eixo fica na primeira ou na última."""
    return bisect_right(limites, preco, 1, len(limites) - 1) - 1
