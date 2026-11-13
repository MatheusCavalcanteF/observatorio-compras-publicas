"""Medição 1: como a API do Compras.gov.br trata datas, paginação e histórico.

Responde:
- a data final das consultas é inclusiva? (causa das consultas de um dia só que voltam vazias)
- quantos itens e resultados existem por mês, desde quando (contagem total, não amostra);
- qual é o maior tamanho de página aceito e se páginas profundas respondem;
- quanto tempo o dado mais recente leva para aparecer.

Rodar: python -m investigacao.m01_datas_e_limites
"""
from __future__ import annotations

from datetime import date, timedelta

from investigacao.amostra import dia_seguinte, meses_entre
from investigacao.comum import ITENS, RESULTADOS, Medicao, gravar

PRIMEIRO_MES = "2021-01"
ULTIMO_MES = "2026-11"
HOJE = "2026-11-13"  # dia da coleta; fixo para que a medição repita as mesmas consultas


def itens(m: Medicao, inicio: str, fim: str, **filtros) -> int:
    return m.contar(ITENS, {"dataInclusaoPncpInicial": inicio, "dataInclusaoPncpFinal": fim, **filtros})


def resultados(m: Medicao, inicio: str, fim: str) -> int:
    return m.contar(RESULTADOS, {"dataResultadoPncpInicial": inicio, "dataResultadoPncpFinal": fim})


def primeiro_dia_do_mes_seguinte(mes: str) -> str:
    ano, numero = map(int, mes.split("-"))
    return f"{ano + 1}-01-01" if numero == 12 else f"{ano}-{numero + 1:02d}-01"


def ultimo_dia(mes: str) -> str:
    return (date.fromisoformat(primeiro_dia_do_mes_seguinte(mes)) - timedelta(days=1)).isoformat()


def main() -> None:
    m = Medicao()

    # 1. Semântica da data final. Se janelas vizinhas que repetem o dia do meio somam o
    #    total da janela inteira, o dia final não está incluído.
    semana = itens(m, "2026-08-10", "2026-08-16")
    datas_itens = {
        "janela_10_a_16": semana,
        "janela_10_a_13": itens(m, "2026-08-10", "2026-08-13"),
        "janela_13_a_16": itens(m, "2026-08-13", "2026-08-16"),
        "janela_10_a_12": itens(m, "2026-08-10", "2026-08-12"),
        "janela_12_a_13": itens(m, "2026-08-12", "2026-08-13"),
        "janela_12_a_12": itens(m, "2026-08-12", "2026-08-12"),
        "janela_16_a_17": itens(m, "2026-08-16", "2026-08-17"),
        "janela_10_a_17": itens(m, "2026-08-10", "2026-08-17"),
    }
    datas_itens["soma_10a13_mais_13a16"] = datas_itens["janela_10_a_13"] + datas_itens["janela_13_a_16"]
    datas_itens["data_final_exclusiva"] = (
        datas_itens["soma_10a13_mais_13a16"] == semana
        and datas_itens["janela_12_a_12"] == 0
        and datas_itens["janela_10_a_16"] + datas_itens["janela_16_a_17"] == datas_itens["janela_10_a_17"])
    datas_resultados = {
        "janela_12_a_12": resultados(m, "2026-08-12", "2026-08-12"),
        "janela_13_a_13": resultados(m, "2026-08-13", "2026-08-13"),
        "janela_12_a_13": resultados(m, "2026-08-12", "2026-08-13"),
    }
    datas_resultados["data_final_inclusiva"] = (
        datas_resultados["janela_12_a_12"] + datas_resultados["janela_13_a_13"] == datas_resultados["janela_12_a_13"]
        and datas_resultados["janela_12_a_12"] > 0)

    # 2. Os dias 1 a 3 de setembro de 2026: cada dia consultado sozinho, das duas formas.
    setembro = []
    for dia in ("2026-08-31", "2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"):
        setembro.append({"dia": dia, "inicial_igual_a_final": itens(m, dia, dia),
                         "final_no_dia_seguinte": itens(m, dia, dia_seguinte(dia))})

    # 3. Contagem total por mês, desde 2021. Itens: [primeiro dia, primeiro dia do mês seguinte).
    #    Resultados: [primeiro dia, último dia], porque ali a data final é inclusiva.
    por_mes = []
    for mes in meses_entre(PRIMEIRO_MES, ULTIMO_MES):
        por_mes.append({"mes": mes,
                        "itens": itens(m, f"{mes}-01", primeiro_dia_do_mes_seguinte(mes)),
                        "resultados": resultados(m, f"{mes}-01", ultimo_dia(mes))})
    com_itens = [linha["mes"] for linha in por_mes if linha["itens"]]
    com_resultados = [linha["mes"] for linha in por_mes if linha["resultados"]]

    # 4. Material, serviço e itens com resultado em um mês (contagem total). Com filtro, a
    #    consulta de um ano inteiro passou do tempo limite; por isso a janela é de um mês.
    janela = ("2026-08-01", "2026-09-01")
    filtros_agosto = {"itens": itens(m, *janela),
                      "material": itens(m, *janela, materialOuServico="M"),
                      "servico": itens(m, *janela, materialOuServico="S"),
                      "com_resultado": itens(m, *janela, temResultado="true")}

    # 5. Atraso: itens incluídos e resultados em cada dia das quatro semanas antes da coleta.
    recentes = []
    dia = date.fromisoformat(HOJE) - timedelta(days=29)
    while dia.isoformat() <= HOJE:
        texto = dia.isoformat()
        recentes.append({"dia": texto, "itens": itens(m, texto, dia_seguinte(texto)),
                         "resultados": resultados(m, texto, texto)})
        dia += timedelta(days=1)
    com_dado = [linha["dia"] for linha in recentes if linha["itens"]]
    com_resultado = [linha["dia"] for linha in recentes if linha["resultados"]]
    atraso = {
        "dia_da_coleta": HOJE,
        "ultimo_dia_com_itens": max(com_dado) if com_dado else None,
        "ultimo_dia_com_resultados": max(com_resultado) if com_resultado else None,
        "dias_sem_itens_ate_a_coleta": (date.fromisoformat(HOJE) - date.fromisoformat(max(com_dado))).days
        if com_dado else None,
    }

    # 6. Paginação: tamanho acima do documentado e a última página de uma consulta de um mês.
    #    A última página da consulta de um ano inteiro (página 5.615) não respondeu em 90 s
    #    durante a investigação; a medição usa a janela de um mês, que responde.
    mes = {"dataInclusaoPncpInicial": "2026-08-01", "dataInclusaoPncpFinal": "2026-09-01"}
    grande = m.obter(ITENS, {"dataInclusaoPncpInicial": "2026-01-01", "dataInclusaoPncpFinal": "2027-01-01",
                             "pagina": 1, "tamanhoPagina": 501})
    primeira = m.json(ITENS, {**mes, "pagina": 1, "tamanhoPagina": 500})
    ultima = m.obter(ITENS, {**mes, "pagina": primeira["totalPaginas"], "tamanhoPagina": 500})
    paginacao = {
        "tamanho_501_status": grande.status,
        "tamanho_501_mensagem": grande.texto()[:200] if grande.status != 200 else None,
        "tamanho_500_registros": len(primeira["resultado"]),
        "consulta_de_agosto_total_paginas": primeira["totalPaginas"],
        "ultima_pagina_status": ultima.status,
        "ultima_pagina_registros": len(ultima.json().get("resultado", [])) if ultima.status == 200 else None,
        "ultima_pagina_segundos": ultima.segundos,
        "primeira_pagina_segundos": m.obter(ITENS, {**mes, "pagina": 1, "tamanhoPagina": 500}).segundos,
    }

    gravar("m01_datas_e_limites", __doc__.splitlines()[0], m, {
        "tipo": "contagem total devolvida pela API (campo totalRegistros), não amostra",
        "datas_itens_agosto_2026": datas_itens,
        "datas_resultados_agosto_2026": datas_resultados,
        "setembro_2026_dia_a_dia": setembro,
        "primeiro_mes_com_itens": com_itens[0] if com_itens else None,
        "primeiro_mes_com_resultados": com_resultados[0] if com_resultados else None,
        "por_mes": por_mes,
        "agosto_2026_por_filtro": filtros_agosto,
        "atraso": atraso,
        "ultimos_dias_antes_da_coleta": recentes,
        "paginacao": paginacao,
    })


if __name__ == "__main__":
    main()
