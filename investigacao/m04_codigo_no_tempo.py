"""Medição 4: desde quando os itens do módulo de contratações deixam de trazer código de catálogo.

A amostra (medição 3) mostrou cobertura de código perto de zero a partir de junho de 2026.
Aqui a queda é localizada com contagens totais:

1. itens da classe 7510 (artigos de escritório, uma das mais frequentes) por mês de inclusão;
2. no mês em que a contagem desaba, a mesma contagem dia a dia;
3. conferência cruzada: compras recentes que aparecem COM código na pesquisa de preços são
   consultadas no módulo de contratações, pelo identificador da compra, para ver se o mesmo
   item está lá sem código.

Rodar: python -m investigacao.m04_codigo_no_tempo
"""
from __future__ import annotations

import calendar
from collections import defaultdict

from investigacao.amostra import SEMENTE, dia_seguinte, gerador, meses_entre
from investigacao.comum import COMPRAS, ITENS, Medicao, gravar
from investigacao.m01_datas_e_limites import primeiro_dia_do_mes_seguinte
from investigacao.m05_precos import baixar_precos
from investigacao.m13_causas_de_valor_atipico import identificador_da_compra

CLASSE = 7510
MESES = meses_entre("2025-01", "2026-10")
ITENS_POR_ID = COMPRAS + "/modulo-contratacoes/2.1_consultarItensContratacoes_PNCP_14133_Id"
CODIGO_DE_CONFERENCIA = 462824
COMPRAS_CONFERIDAS = 8


def compras_recentes(precos: list[dict], limite: str) -> list[str]:
    """Identificadores das compras com data depois de `limite`, só dos registros que dizem o item."""
    return sorted({identificador_da_compra(registro) for registro in precos
                   if (registro.get("dataCompra") or "") > limite and registro.get("idCompraItem")})


def conferir_compras(m: Medicao, precos: list[dict], compras: list[str]) -> dict:
    """Procura no módulo de contratações os itens que a pesquisa de preços traz de cada compra.

    Só 200 sem itens, 204 e 404 dizem que a compra não está lá. Outro status é falha da consulta e interrompe a medição.
    """
    da_compra = defaultdict(list)
    for registro in precos:
        if registro.get("idCompraItem"):
            da_compra[identificador_da_compra(registro)].append(registro)
    conferencia = {"itens_conferidos": 0, "achados_no_modulo_de_contratacoes": 0, "com_codigo_la": 0,
                   "com_resultado_la": 0, "compras_nao_encontradas": 0}
    for compra in compras:
        resposta = m.obter(ITENS_POR_ID, {"tipo": "idCompra", "codigo": compra})
        if resposta.status not in (200, 204, 404):
            raise RuntimeError(f"Resposta {resposta.status} em {resposta.url}")
        linhas = resposta.json().get("resultado", []) if resposta.status == 200 else []
        if not linhas:
            conferencia["compras_nao_encontradas"] += 1
        por_item = defaultdict(list)
        for linha in linhas:
            por_item[linha["idCompraItem"]].append(linha)
        for registro in da_compra[compra]:
            conferencia["itens_conferidos"] += 1
            la = por_item.get(registro["idCompraItem"])
            if la:
                conferencia["achados_no_modulo_de_contratacoes"] += 1
                conferencia["com_codigo_la"] += any(linha.get("codItemCatalogo") for linha in la)
                conferencia["com_resultado_la"] += any(linha.get("temResultado") for linha in la)
    return conferencia


def main() -> None:
    m = Medicao()
    por_mes = []
    for mes in MESES:
        janela = {"dataInclusaoPncpInicial": f"{mes}-01", "dataInclusaoPncpFinal": primeiro_dia_do_mes_seguinte(mes)}
        por_mes.append({"mes": mes, "itens": m.contar(ITENS, janela),
                        "itens_da_classe": m.contar(ITENS, {**janela, "codigoClasse": CLASSE})})

    # Mês da queda: o primeiro em que a classe cai a menos de um quinto do mês anterior.
    mes_da_queda = None
    for anterior, atual in zip(por_mes, por_mes[1:]):
        if anterior["itens_da_classe"] >= 100 and atual["itens_da_classe"] < anterior["itens_da_classe"] / 5:
            mes_da_queda = atual["mes"]
            break
    por_dia = []
    if mes_da_queda:
        indice = MESES.index(mes_da_queda)
        for mes in MESES[indice - 1:indice + 1]:
            ano, numero = map(int, mes.split("-"))
            for dia in range(1, calendar.monthrange(ano, numero)[1] + 1):
                texto = f"{mes}-{dia:02d}"
                quantidade = m.contar(ITENS, {"dataInclusaoPncpInicial": texto,
                                              "dataInclusaoPncpFinal": dia_seguinte(texto), "codigoClasse": CLASSE})
                por_dia.append({"dia": texto, "itens_da_classe": quantidade})
    com_classe = [linha["dia"] for linha in por_dia if linha["itens_da_classe"]]

    # Conferência cruzada com a pesquisa de preços.
    precos = baixar_precos(m, CODIGO_DE_CONFERENCIA)
    limite = (max(com_classe) if com_classe else "2026-06-01")
    recentes = compras_recentes(precos, limite)
    sorteadas = sorted(gerador(SEMENTE, "conferencia").sample(recentes, min(COMPRAS_CONFERIDAS, len(recentes))))
    conferencia = conferir_compras(m, precos, sorteadas)

    gravar("m04_codigo_no_tempo", __doc__.splitlines()[0], m, {
        "tipo": "contagem total devolvida pela API, mais uma conferência em compras sorteadas",
        "classe": CLASSE,
        "por_mes": por_mes,
        "mes_da_queda": mes_da_queda,
        "ultimo_dia_com_itens_da_classe": max(com_classe) if com_classe else None,
        "por_dia_em_torno_da_queda": por_dia,
        "conferencia_com_a_pesquisa_de_precos": {
            "codigo": CODIGO_DE_CONFERENCIA,
            "compras_com_data_posterior_a_queda": len(recentes),
            "compras_sorteadas": len(sorteadas),
            **conferencia,
        },
    })


if __name__ == "__main__":
    main()
