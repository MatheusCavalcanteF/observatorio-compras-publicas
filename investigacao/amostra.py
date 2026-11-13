"""Sorteios da investigação, sempre com semente fixa.

O desenho da amostra de itens tem dois estágios:

1. sorteio de dias dentro de cada mês, com a mesma chance para cada dia;
2. consulta do total de páginas de cada dia sorteado e repartição das páginas da
   amostra na proporção desse total; dentro do dia, as páginas são sorteadas sem
   reposição.

Como um dia com o dobro de páginas recebe o dobro de páginas sorteadas, cada registro
dos dias sorteados tem aproximadamente a mesma chance de entrar na amostra.
"""
from __future__ import annotations

import calendar
import random
from datetime import date, timedelta

SEMENTE = 20261113


def gerador(semente: int, *rotulos) -> random.Random:
    """Gerador próprio para cada uso, para que mudar um sorteio não altere os outros."""
    return random.Random("|".join([str(semente), *map(str, rotulos)]))


def meses_entre(inicio: str, fim: str) -> list[str]:
    """Meses de 'AAAA-MM' a 'AAAA-MM', inclusive."""
    ano, mes = map(int, inicio.split("-"))
    ano_fim, mes_fim = map(int, fim.split("-"))
    meses = []
    while (ano, mes) <= (ano_fim, mes_fim):
        meses.append(f"{ano:04d}-{mes:02d}")
        ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
    return meses


def sortear_dias(meses: list[str], por_mes: int, semente: int = SEMENTE, rotulo: str = "dias") -> list[str]:
    dias = []
    for mes in meses:
        ano, numero = map(int, mes.split("-"))
        ultimo = calendar.monthrange(ano, numero)[1]
        escolhidos = gerador(semente, rotulo, mes).sample(range(1, ultimo + 1), por_mes)
        dias += [f"{mes}-{dia:02d}" for dia in sorted(escolhidos)]
    return dias


def dia_seguinte(dia: str) -> str:
    return (date.fromisoformat(dia) + timedelta(days=1)).isoformat()


def repartir_proporcional(totais: dict[str, int], quantidade: int) -> dict[str, int]:
    """Reparte `quantidade` entre as chaves na proporção dos totais (método dos maiores restos).

    Nenhuma chave recebe mais do que o próprio total; o que sobra é redistribuído.
    """
    totais = {chave: int(total) for chave, total in totais.items() if int(total) > 0}
    partes = {chave: 0 for chave in totais}
    quantidade = min(int(quantidade), sum(totais.values()))
    while quantidade > 0:
        livres = {chave: total - partes[chave] for chave, total in totais.items() if total > partes[chave]}
        soma = sum(totais[chave] for chave in livres)
        cotas = {chave: quantidade * totais[chave] / soma for chave in livres}
        dadas = 0
        for chave, cota in cotas.items():
            parte = min(int(cota), livres[chave])
            partes[chave] += parte
            dadas += parte
        if dadas == 0:
            # Só restos: entrega uma unidade por chave, do maior resto para o menor.
            ordem = sorted(livres, key=lambda chave: (-(cotas[chave] - int(cotas[chave])), chave))
            for chave in ordem[:quantidade]:
                partes[chave] += 1
                dadas += 1
        quantidade -= dadas
    return partes


def sortear_paginas(totais: dict[str, int], quantidade: int, semente: int = SEMENTE,
                    rotulo: str = "paginas") -> list[tuple[str, int]]:
    """Pares (dia, página) sorteados na proporção do total de páginas de cada dia."""
    partes = repartir_proporcional(totais, quantidade)
    pares = []
    for dia in sorted(partes):
        paginas = gerador(semente, rotulo, dia).sample(range(1, int(totais[dia]) + 1), partes[dia])
        pares += [(dia, pagina) for pagina in sorted(paginas)]
    return pares


def intervalo_por_conglomerado(grupos: list[tuple[int, int]], semente: int = SEMENTE,
                               repeticoes: int = 2000, rotulo: str = "intervalo") -> tuple[float, float]:
    """Intervalo de 95% para uma proporção, reamostrando páginas inteiras.

    `grupos` traz (acertos, total) de cada página. Itens da mesma página costumam vir da
    mesma compra, então reamostrar itens soltos daria um intervalo estreito demais.
    """
    grupos = [grupo for grupo in grupos if grupo[1] > 0]
    if not grupos:
        return (float("nan"), float("nan"))
    sorteio = gerador(semente, rotulo, len(grupos))
    valores = []
    for _ in range(repeticoes):
        escolha = sorteio.choices(grupos, k=len(grupos))
        valores.append(sum(a for a, _ in escolha) / sum(t for _, t in escolha))
    valores.sort()
    return valores[int(0.025 * repeticoes)], valores[int(0.975 * repeticoes) - 1]
