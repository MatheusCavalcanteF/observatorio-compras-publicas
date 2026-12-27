"""Medição 3: amostra aleatória de itens de compra (Compras.gov.br, módulo de contratações).

Desenho:
1. universo: itens incluídos de novembro de 2025 a outubro de 2026 (12 meses);
2. em cada mês, DIAS_POR_MES dias sorteados com a mesma chance;
3. para cada dia sorteado, uma consulta devolve o total de páginas de 500 itens;
4. PAGINAS páginas são repartidas entre os dias na proporção desse total e sorteadas
   dentro de cada dia, sem reposição. Semente fixa.

Limitações, que valem para todo número que sai daqui:
- é uma amostra por conglomerado: só entram dias sorteados, e uma página traz itens
  vizinhos, muitas vezes da mesma compra. Os intervalos de 95% reamostram páginas inteiras
  e por isso captam a variação entre páginas, mas não a variação entre dias não sorteados;
- dias com poucos itens (fins de semana) podem receber zero página;
- a consulta devolve linhas, e um item pode ocupar mais de uma linha. Itens com várias
  linhas têm mais chance de entrar, e linhas do mesmo item em páginas não sorteadas ficam
  de fora, o que pode esconder um resultado;
- a esfera vem do cadastro de UASG, não do item; UASG fora do cadastro fica "sem esfera";
- a classe só existe para item com código de catálogo, então a quebra por classe descreve
  os itens com código, e a quebra de todos os itens usa material/serviço e a categoria.

Rodar: python -m investigacao.m03_amostra_itens
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import datetime

from investigacao import estatistica, privacidade, texto
from investigacao.amostra import (SEMENTE, dia_seguinte, intervalo_por_conglomerado, meses_entre, sortear_dias,
                                  sortear_paginas)
from investigacao.comum import ITENS, PASTA_DADOS, Medicao, gravar, proporcao
from investigacao.m02_cadastro_orgaos import ESFERAS, carregar_mapa

MESES = meses_entre("2025-11", "2026-10")
DIAS_POR_MES = 2
PAGINAS = 120
TAMANHO = 500
EXTRATO = PASTA_DADOS / "derivado" / "amostra_itens.jsonl"
CRITERIO_DE_PRECO_UNITARIO = "Menor preço"  # valor de criterioJulgamentoNome; só ele entra na dispersão
CORTE_DO_CODIGO = "2026-04-18"


def janela(dia: str) -> dict:
    # A data final é exclusiva nesta consulta (medição 1): um dia é [dia, dia seguinte).
    return {"dataInclusaoPncpInicial": dia, "dataInclusaoPncpFinal": dia_seguinte(dia), "tamanhoPagina": TAMANHO}


def coletar(m: Medicao):
    dias = sortear_dias(MESES, DIAS_POR_MES, SEMENTE, "itens")
    totais, registros_por_dia = {}, {}
    for dia in dias:
        primeira = m.json(ITENS, {**janela(dia), "pagina": 1})
        totais[dia] = int(primeira["totalPaginas"])
        registros_por_dia[dia] = int(primeira["totalRegistros"])
    sorteadas = sortear_paginas(totais, PAGINAS, SEMENTE, "itens")
    paginas = []
    for dia, pagina in sorteadas:
        corpo = m.json(ITENS, {**janela(dia), "pagina": pagina})
        paginas.append({"dia": dia, "pagina": pagina, "itens": corpo["resultado"]})
    return dias, totais, registros_por_dia, paginas


def dias_entre(inicio: str | None, fim: str | None) -> int | None:
    if not inicio or not fim:
        return None
    try:
        return (datetime.fromisoformat(fim[:10]) - datetime.fromisoformat(inicio[:10])).days
    except ValueError:
        return None


def tabela(itens: list[dict], chave) -> list[dict]:
    """Cobertura de código e de resultado por grupo, com o tamanho de cada grupo."""
    grupos = defaultdict(lambda: Counter())
    for item in itens:
        grupo = grupos[chave(item)]
        grupo["itens"] += 1
        grupo["com_codigo"] += item["tem_codigo"]
        grupo["com_resultado"] += item["tem_resultado"]
        grupo["com_codigo_e_resultado"] += item["tem_codigo"] and item["tem_resultado"]
    linhas = []
    for nome, grupo in sorted(grupos.items(), key=lambda par: (-par[1]["itens"], str(par[0]))):
        linhas.append({"grupo": nome, "itens": grupo["itens"],
                       "com_codigo": proporcao(grupo["com_codigo"], grupo["itens"]),
                       "com_resultado": proporcao(grupo["com_resultado"], grupo["itens"]),
                       "com_codigo_e_resultado": proporcao(grupo["com_codigo_e_resultado"], grupo["itens"])})
    return linhas


def com_intervalo(paginas: list[list[dict]], condicao, base=lambda item: True) -> dict:
    grupos = [(sum(1 for item in pagina if base(item) and condicao(item)), sum(1 for item in pagina if base(item)))
              for pagina in paginas]
    parte, total = sum(g[0] for g in grupos), sum(g[1] for g in grupos)
    baixo, alto = intervalo_por_conglomerado(grupos, SEMENTE)
    return {"proporcao": proporcao(parte, total), "ic95": [round(baixo, 4), round(alto, 4)], "n": total}


def dispersao_dos_precos(grupos: dict[tuple, list[float]]) -> list[dict]:
    """Quanto variam os preços de cada grupo de código e unidade que tem o mínimo da regra."""
    dispersao = []
    for (codigo, unidade), lidos in grupos.items():
        precos = [preco for preco in lidos if estatistica.preco_valido(preco)]
        if len(precos) >= estatistica.MINIMO_PARA_REGRA:
            resumo = estatistica.resumo(precos)
            limites = estatistica.limites_de_valor_atipico(precos)
            dispersao.append({"codigo": codigo, "unidade": unidade, "n": resumo["n"],
                              "razao_max_min": estatistica.arredondar(resumo["razao_max_min"], 1),
                              "razao_q3_q1": estatistica.arredondar(resumo["razao_q3_q1"], 2),
                              "valores_atipicos": sum(1 for preco in precos if estatistica.e_valor_atipico(preco, limites))})
    return dispersao


def resumo_da_dispersao(dispersao: list[dict]) -> dict:
    """As razões de todos os grupos. A que não cabe num float é None e conta como a maior."""
    razoes = estatistica.em_ordem([linha["razao_max_min"] for linha in dispersao])
    razoes_quartis = estatistica.em_ordem([linha["razao_q3_q1"] for linha in dispersao])
    return {
        "razao_max_min": {"mediana": estatistica.quantil(razoes, 0.5), "q3": estatistica.quantil(razoes, 0.75),
                          "maxima": razoes[-1]} if razoes else None,
        "razao_q3_q1": {"mediana": estatistica.quantil(razoes_quartis, 0.5),
                        "q3": estatistica.quantil(razoes_quartis, 0.75)} if razoes_quartis else None,
        "dez_grupos_mais_dispersos": sorted(
            dispersao, key=lambda linha: -math.inf if linha["razao_max_min"] is None else -linha["razao_max_min"])[:10]}


def main() -> None:
    m = Medicao()
    dias, totais, registros_por_dia, paginas_brutas = coletar(m)
    mapa = carregar_mapa()

    # A consulta devolve linhas, não itens: o mesmo item pode vir em mais de uma linha, com
    # dados de resultado diferentes (por exemplo, uma linha sem resultado e outra com). Cada
    # item fica com uma linha só: a que tem resultado e, entre essas, a de atualização mais
    # recente. O item conta na primeira página em que apareceu.
    linhas_por_item, primeira_pagina, total_de_linhas, bytes_json = defaultdict(list), {}, 0, 0
    for indice, pagina in enumerate(paginas_brutas):
        for bruto in pagina["itens"]:
            total_de_linhas += 1
            bytes_json += len(json.dumps(bruto, ensure_ascii=False).encode("utf-8"))
            linhas_por_item[bruto["idCompraItem"]].append(bruto)
            primeira_pagina.setdefault(bruto["idCompraItem"], indice)
    identicas = sum(len(linhas) - len({json.dumps(linha, sort_keys=True) for linha in linhas})
                    for linhas in linhas_por_item.values())
    paginas = [[] for _ in paginas_brutas]
    for identificador, linhas_do_item in linhas_por_item.items():
        bruto = max(linhas_do_item, key=lambda linha: (bool(linha.get("temResultado")),
                                                       linha.get("dataAtualizacaoPncp") or ""))
        pagina = paginas_brutas[primeira_pagina[identificador]]
        linhas = paginas[primeira_pagina[identificador]]
        fornecedores = {linha.get("codFornecedor") for linha in linhas_do_item if linha.get("temResultado")}
        uasg = mapa.get(str(bruto.get("unidadeOrgaoCodigoUnidade") or "").strip(), {})
        fornecedor = privacidade.classificar_fornecedor(bruto.get("codFornecedor"), bruto.get("nomeFornecedor"))
        linhas.append({
            "id": bruto["idCompraItem"], "compra": bruto["idCompra"], "controle_pncp": bruto.get("numeroControlePNCPCompra"),
            "dia": pagina["dia"], "mes": pagina["dia"][:7],
            "esfera": ESFERAS.get(uasg.get("esfera"), "sem esfera no cadastro"),
            "uf": uasg.get("uf"), "uasg": bruto.get("unidadeOrgaoCodigoUnidade"),
            "tipo": {"M": "material", "S": "serviço"}.get(bruto.get("materialOuServico"), "não informado"),
            "categoria": bruto.get("itemCategoriaNome") or "não informada",
            "codigo": bruto.get("codItemCatalogo"), "classe": bruto.get("codigoClasse"),
            "grupo": bruto.get("codigoGrupo"), "pdm": bruto.get("codigoPdm"),
            "tem_codigo": bruto.get("codItemCatalogo") is not None,
            "tem_resultado": bool(bruto.get("temResultado")),
            "unidade_bruta": bruto.get("unidadeMedida"),
            "unidade": texto.normalizar_unidade(bruto.get("unidadeMedida")),
            "criterio": bruto.get("criterioJulgamentoNome") or "não informado",
            "situacao": bruto.get("situacaoCompraItemNome") or "não informada",
            "sigiloso": bool(bruto.get("orcamentoSigiloso")),
            "quantidade": bruto.get("quantidade"), "valor_estimado": bruto.get("valorUnitarioEstimado"),
            "valor_total": bruto.get("valorTotal") or 0.0,
            "preco": bruto.get("valorUnitarioResultado"), "valor_total_resultado": bruto.get("valorTotalResultado"),
            "fornecedor_classe": fornecedor if bruto.get("temResultado") else None,
            "dias_ate_resultado": dias_entre(bruto.get("dataInclusaoPncp"), bruto.get("dataResultado")),
            "dias_ate_atualizacao": dias_entre(bruto.get("dataInclusaoPncp"), bruto.get("dataAtualizacaoPncp")),
            "tem_ncm": bool(bruto.get("codigoNCM")),
            "descricao_caracteres": len(bruto.get("descricaoResumida") or ""),
            "linhas": len(linhas_do_item), "fornecedores": len(fornecedores),
            "depois_do_corte": (bruto.get("dataInclusaoPncp") or "")[:10] >= CORTE_DO_CODIGO,
        })
    itens = [item for pagina in paginas for item in pagina]

    # Extrato local para as outras medições. Não leva nome nem documento de fornecedor.
    EXTRATO.parent.mkdir(parents=True, exist_ok=True)
    with EXTRATO.open("w", encoding="utf-8") as saida:
        for item in itens:
            saida.write(json.dumps(item, ensure_ascii=False) + "\n")

    materiais = [item for item in itens if item["tipo"] == "material"]
    com_resultado = [item for item in itens if item["tem_resultado"]]
    eh_material = lambda item: item["tipo"] == "material"  # noqa: E731

    # Unidades: quantas formas escritas existem e quantas sobram depois de padronizar a escrita.
    brutas = Counter(item["unidade_bruta"] for item in itens)
    normalizadas = Counter(item["unidade"] for item in itens)
    variantes = defaultdict(set)
    for item in itens:
        variantes[item["unidade"]].add(item["unidade_bruta"])
    exemplo_unidade = sorted(variantes.get("UNIDADE", []), key=lambda valor: repr(valor))

    # Dispersão de preço: itens com código, resultado e preço positivo, por código e unidade. Como no
    # site, só entram compras com critério confirmado como preço unitário (menor preço). As demais, como
    # maior desconto ou "não se aplica", ficam fora e são contadas por critério.
    grupos = defaultdict(list)
    fora_por_criterio = Counter()
    for item in com_resultado:
        if item["tem_codigo"] and estatistica.preco_valido(item["preco"]):
            if item["criterio"] != CRITERIO_DE_PRECO_UNITARIO:
                fora_por_criterio[item["criterio"]] += 1
                continue
            grupos[(item["codigo"], item["unidade"])].append(item["preco"])
    dispersao = dispersao_dos_precos(grupos)
    atipicos, avaliados = sum(linha["valores_atipicos"] for linha in dispersao), sum(linha["n"] for linha in dispersao)
    codigos_com_preco = defaultdict(set)
    for (codigo, unidade) in grupos:
        codigos_com_preco[codigo].add(unidade)

    valor = sum(item["valor_total"] for item in itens)
    valor_material = sum(item["valor_total"] for item in materiais)
    atrasos = sorted(item["dias_ate_resultado"] for item in com_resultado if item["dias_ate_resultado"] is not None)
    precos_validos = [item for item in com_resultado if item["preco"] is not None]

    classes = Counter((item["grupo"], item["classe"]) for item in itens if item["tem_codigo"])

    gravar("m03_amostra_itens", __doc__.splitlines()[0], m, {
        "tipo": "amostra por conglomerado (dias e páginas); ver limitações no cabeçalho do script",
        "desenho": {
            "meses": MESES, "dias_por_mes": DIAS_POR_MES, "paginas_sorteadas": len(paginas_brutas),
            "tamanho_da_pagina": TAMANHO,
            "dias": [{"dia": dia, "itens_no_dia": registros_por_dia[dia], "paginas_no_dia": totais[dia],
                      "paginas_sorteadas": sum(1 for pagina in paginas_brutas if pagina["dia"] == dia)} for dia in dias],
            "itens_nos_dias_sorteados": sum(registros_por_dia.values()),
            "paginas_nos_dias_sorteados": sum(totais.values()),
        },
        "linhas_recebidas": total_de_linhas,
        "itens_na_amostra": len(itens),
        "itens_com_mais_de_uma_linha": sum(1 for item in itens if item["linhas"] > 1),
        "linhas_repetidas_identicas": identicas,
        "itens_com_mais_de_um_fornecedor_no_resultado": sum(1 for item in itens if item["fornecedores"] > 1),
        "compras_distintas": len({item["compra"] for item in itens}),
        "uasgs_distintas": len({item["uasg"] for item in itens}),
        "bytes_json_por_linha": round(bytes_json / total_de_linhas),
        "geral": {
            "com_codigo": com_intervalo(paginas, lambda item: item["tem_codigo"]),
            "com_resultado": com_intervalo(paginas, lambda item: item["tem_resultado"]),
            "com_codigo_e_resultado": com_intervalo(paginas, lambda item: item["tem_codigo"] and item["tem_resultado"]),
            "material": com_intervalo(paginas, eh_material),
            "material_com_codigo": com_intervalo(paginas, lambda item: item["tem_codigo"], eh_material),
            "material_com_codigo_e_resultado": com_intervalo(
                paginas, lambda item: item["tem_codigo"] and item["tem_resultado"], eh_material),
            "servico_com_codigo": com_intervalo(paginas, lambda item: item["tem_codigo"],
                                                lambda item: item["tipo"] == "serviço"),
            "com_ncm": com_intervalo(paginas, lambda item: item["tem_ncm"]),
            "orcamento_sigiloso": com_intervalo(paginas, lambda item: item["sigiloso"]),
        },
        "por_valor_estimado": {
            "valor_total_estimado_da_amostra": round(valor, 2),
            "parcela_do_valor_em_itens_com_codigo": proporcao(
                sum(item["valor_total"] for item in itens if item["tem_codigo"]), valor),
            "parcela_do_valor_em_material": proporcao(valor_material, valor),
            "parcela_do_valor_de_material_com_codigo": proporcao(
                sum(item["valor_total"] for item in materiais if item["tem_codigo"]), valor_material),
            "maior_item_parcela_do_valor": proporcao(max(item["valor_total"] for item in itens), valor),
        },
        "codigo_antes_e_depois_do_corte": {
            "corte": f"itens incluídos a partir de {CORTE_DO_CODIGO} não trazem código nem classe (medição 4)",
            "antes": com_intervalo(paginas, lambda item: item["tem_codigo"], lambda item: not item["depois_do_corte"]),
            "antes_material": com_intervalo(paginas, lambda item: item["tem_codigo"],
                                            lambda item: not item["depois_do_corte"] and item["tipo"] == "material"),
            "antes_servico": com_intervalo(paginas, lambda item: item["tem_codigo"],
                                           lambda item: not item["depois_do_corte"] and item["tipo"] == "serviço"),
            "antes_material_com_codigo_e_resultado": com_intervalo(
                paginas, lambda item: item["tem_codigo"] and item["tem_resultado"],
                lambda item: not item["depois_do_corte"] and item["tipo"] == "material"),
            "depois": com_intervalo(paginas, lambda item: item["tem_codigo"], lambda item: item["depois_do_corte"]),
            "por_esfera_antes": tabela([item for item in itens if not item["depois_do_corte"]],
                                       lambda item: item["esfera"]),
            "por_esfera_e_tipo_antes": tabela([item for item in itens if not item["depois_do_corte"]],
                                              lambda item: f'{item["esfera"]} / {item["tipo"]}'),
        },
        "por_mes": tabela(itens, lambda item: item["mes"]),
        "por_esfera": tabela(itens, lambda item: item["esfera"]),
        "por_tipo": tabela(itens, lambda item: item["tipo"]),
        "por_esfera_e_tipo": tabela(itens, lambda item: f'{item["esfera"]} / {item["tipo"]}'),
        "por_categoria": tabela(itens, lambda item: item["categoria"]),
        "por_criterio_de_julgamento": tabela(itens, lambda item: item["criterio"]),
        "por_situacao": tabela(itens, lambda item: item["situacao"]),
        "por_uf_10_maiores": tabela(itens, lambda item: item["uf"] or "sem UF")[:10],
        "classes_com_codigo": {
            "itens_com_codigo": sum(classes.values()),
            "classes_distintas": len(classes),
            "codigos_distintos": len({item["codigo"] for item in itens if item["tem_codigo"]}),
            "vinte_maiores": [{"grupo": grupo, "classe": classe, "itens": quantidade}
                              for (grupo, classe), quantidade in classes.most_common(20)],
        },
        "unidades": {
            "formas_escritas_distintas": len(brutas),
            "depois_de_padronizar_a_escrita": len(normalizadas),
            "formas_de_UNIDADE": len(exemplo_unidade),
            "exemplos_de_UNIDADE": [repr(valor) for valor in exemplo_unidade[:8]],
            "dez_mais_comuns": [{"unidade": unidade, "itens": quantidade}
                                for unidade, quantidade in normalizadas.most_common(10)],
            "itens_sem_unidade": brutas.get(None, 0) + brutas.get("", 0),
        },
        "resultado": {
            "itens_com_resultado": len(com_resultado),
            "fornecedor_por_classe": dict(Counter(item["fornecedor_classe"] for item in com_resultado).most_common()),
            "preco_ausente": sum(1 for item in com_resultado if item["preco"] is None),
            "preco_zero": sum(1 for item in precos_validos if item["preco"] == 0),
            "preco_ate_um_centavo": sum(1 for item in precos_validos if 0 < item["preco"] < 0.01),
            "dias_da_inclusao_ao_resultado": {
                "n": len(atrasos),
                "q1": estatistica.quantil(atrasos, 0.25), "mediana": estatistica.quantil(atrasos, 0.5),
                "q3": estatistica.quantil(atrasos, 0.75), "p90": estatistica.quantil(atrasos, 0.9),
                "negativos": sum(1 for dias in atrasos if dias < 0),
            } if atrasos else None,
        },
        "dispersao_de_precos": {
            "regra": f"grupos de mesmo código e mesma unidade com pelo menos {estatistica.MINIMO_PARA_REGRA} preços, "
                     "só com as compras de critério menor preço",
            "itens_fora_dos_grupos_por_criterio": dict(fora_por_criterio.most_common()),
            "grupos_codigo_unidade_com_preco": len(grupos),
            "codigos_com_preco": len(codigos_com_preco),
            "codigos_com_mais_de_uma_unidade": sum(1 for unidades in codigos_com_preco.values() if len(unidades) > 1),
            "grupos_avaliados": len(dispersao),
            "precos_avaliados": avaliados,
            "valores_atipicos": atipicos,
            "parcela_de_valores_atipicos": proporcao(atipicos, avaliados),
            **resumo_da_dispersao(dispersao),
        },
    })


if __name__ == "__main__":
    main()
