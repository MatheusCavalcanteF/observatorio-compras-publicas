"""Medição 8: PNCP comparado com o Compras.gov.br (sobreposição, esferas e código de catálogo).

Passos:
1. DIAS dias sorteados entre os dias úteis da amostra de itens (medição 3);
2. no PNCP, total de contratações publicadas em cada dia, por modalidade (contagem total);
3. PAGINAS páginas de 50 contratações, repartidas entre os pares (dia, modalidade) na
   proporção do total de páginas de cada par e sorteadas sem reposição;
4. no Compras.gov.br, todas as contratações publicadas nos mesmos dias (contagem total);
5. cruzamento pelo número de controle do PNCP;
6. itens de COMPRAS_COM_ITENS contratações sorteadas da amostra do passo 3, para medir o
   preenchimento do código de catálogo e dos demais campos no PNCP.
7. na esfera municipal, cruzar a amostra com o Compras.gov.br e separar os itens por cobertura.

Limitações: três dias não representam o ano; a amostra do passo 3 é por conglomerado
(páginas); o sistema de origem vem do campo "usuarioNome" do PNCP.

Rodar: python -m investigacao.m08_pncp
"""
from __future__ import annotations

import json
from collections import Counter

from investigacao import cobertura_municipal
from investigacao.amostra import SEMENTE, dia_seguinte, gerador, sortear_paginas
from investigacao.comum import CONTRATACOES, PASTA_RESULTADOS, PNCP_API, PNCP_CONSULTA, Medicao, gravar, proporcao

DIAS = 3
PAGINAS = 40
COMPRAS_COM_ITENS = 80
MODALIDADES = range(1, 15)
ORIGEM_COMPRAS = "Compras.gov.br"
ESFERAS = {"F": "federal", "E": "estadual", "M": "municipal", "D": "distrital", "N": "não se aplica"}
PUBLICACAO = PNCP_CONSULTA + "/contratacoes/publicacao"


def dias_da_medicao() -> list[str]:
    desenho = json.loads((PASTA_RESULTADOS / "m03_amostra_itens.json").read_text(encoding="utf-8"))["desenho"]
    uteis = sorted(linha["dia"] for linha in desenho["dias"] if linha["paginas_no_dia"] >= 10)
    return sorted(gerador(SEMENTE, "pncp-dias").sample(uteis, DIAS))


def pagina_pncp(m: Medicao, dia: str, modalidade: int, pagina: int, tamanho: int) -> dict:
    resposta = m.obter(PUBLICACAO, {"dataInicial": dia.replace("-", ""), "dataFinal": dia.replace("-", ""),
                                    "codigoModalidadeContratacao": modalidade, "pagina": pagina, "tamanhoPagina": tamanho})
    if resposta.status not in (200, 204):
        raise RuntimeError(f"Resposta {resposta.status} em {resposta.url}")
    if resposta.status == 204 or not resposta.corpo:
        return {"totalRegistros": 0, "totalPaginas": 0, "data": []}
    return resposta.json()


def contratacoes_compras_gov(m: Medicao, dia: str) -> tuple[dict, dict, dict]:
    """Todas as contratações do Compras.gov.br publicadas no dia, por número de controle do PNCP."""
    registros, por_modalidade, recebidas = {}, {}, dict.fromkeys(MODALIDADES, 0)
    for modalidade in MODALIDADES:
        pagina = 1
        while True:
            # A data final é exclusiva, como na consulta de itens (conferido na medição 1 para itens
            # e aqui pela data de publicação de cada registro devolvido).
            resposta = m.obter(CONTRATACOES, {"dataPublicacaoPncpInicial": dia, "dataPublicacaoPncpFinal": dia_seguinte(dia),
                                              "codigoModalidade": modalidade, "pagina": pagina, "tamanhoPagina": 500})
            if resposta.status != 200:
                por_modalidade[modalidade] = f"status {resposta.status}"
                break
            corpo = resposta.json()
            total = corpo["totalRegistros"]
            if por_modalidade.setdefault(modalidade, total) != total:
                por_modalidade[modalidade] = "total mudou entre páginas"
            recebidas[modalidade] += len(corpo["resultado"])
            for linha in corpo["resultado"]:
                registros[linha.get("numeroControlePNCP")] = linha
            if pagina >= corpo["totalPaginas"]:
                break
            pagina += 1
    return registros, por_modalidade, recebidas


def amostra_de_contratacoes(m: Medicao, dias: list[str]) -> tuple[list[dict], list[dict], dict, dict]:
    """Linhas da amostra, contratações sem repetição, total de registros por dia e modalidade e nomes das modalidades."""
    # 2. Totais do PNCP por dia e modalidade.
    totais, registros, nomes = {}, {}, {}
    for dia in dias:
        for modalidade in MODALIDADES:
            corpo = pagina_pncp(m, dia, modalidade, 1, 50)
            if corpo["totalRegistros"]:
                totais[f"{dia}|{modalidade}"] = int(corpo["totalPaginas"])
                registros[f"{dia}|{modalidade}"] = int(corpo["totalRegistros"])
                nomes[modalidade] = corpo["data"][0]["modalidadeNome"]

    # 3. Amostra de páginas do PNCP.
    amostra = []
    for chave, pagina in sortear_paginas(totais, PAGINAS, SEMENTE, "pncp"):
        dia, modalidade = chave.split("|")
        for linha in pagina_pncp(m, dia, int(modalidade), pagina, 50)["data"]:
            amostra.append({**linha, "dia": dia})
    vistos, unicos = set(), []
    for linha in amostra:
        if linha.get("numeroControlePNCP") and linha["numeroControlePNCP"] not in vistos:
            vistos.add(linha["numeroControlePNCP"])
            unicos.append(linha)
    return amostra, unicos, registros, nomes


def origem(linha: dict) -> str:
    return (linha.get("usuarioNome") or "não informado").strip()


def itens_das_sorteadas(m: Medicao, unicos: list[dict]) -> list[tuple[dict, list[dict]]]:
    """Passo 6: as contratações sorteadas, cada uma com a primeira página de itens.

    200 sem corpo, 204 e 404 dizem que a contratação não tem itens lá. Outro status é falha da consulta e interrompe a medição.
    """
    pares = []
    for linha in gerador(SEMENTE, "pncp-itens").sample(unicos, min(COMPRAS_COM_ITENS, len(unicos))):
        endereco = (f"{PNCP_API}/orgaos/{linha['orgaoEntidade']['cnpj']}/compras/"
                    f"{linha['anoCompra']}/{linha['sequencialCompra']}/itens")
        resposta = m.obter(endereco, {"pagina": 1, "tamanhoPagina": 50})
        if resposta.status not in (200, 204, 404):
            raise RuntimeError(f"Resposta {resposta.status} em {resposta.url}")
        pares.append((linha, resposta.json() if resposta.status == 200 and resposta.corpo else []))
    return pares


def main() -> None:
    m = Medicao()
    dias = dias_da_medicao()
    amostra, unicos, registros, nomes = amostra_de_contratacoes(m, dias)

    # 4 e 5. Compras.gov.br nos mesmos dias e cruzamento.
    compras_gov, compras_gov_por_dia = {}, {}
    for dia in dias:
        do_dia, por_modalidade, recebidas = contratacoes_compras_gov(m, dia)
        compras_gov.update(do_dia)
        compras_gov_por_dia[dia] = {"contratacoes": len(do_dia), "por_modalidade_do_compras_gov": por_modalidade,
                                       "linhas_recebidas_por_modalidade": recebidas}
    # Com uma consulta incompleta, a contagem do dia é parcial e a razão sairia menor do que é.
    for do_dia in compras_gov_por_dia.values():
        do_dia["consulta_completa"] = cobertura_municipal.dia_completo(do_dia, MODALIDADES)
    completa = all(do_dia["consulta_completa"] for do_dia in compras_gov_por_dia.values())

    def esfera(linha) -> str:
        return ESFERAS.get((linha.get("orgaoEntidade") or {}).get("esferaId"), "não informada")

    da_origem = [linha for linha in unicos if origem(linha) == ORIGEM_COMPRAS]
    de_fora = [linha for linha in unicos if origem(linha) != ORIGEM_COMPRAS]
    por_esfera = {}
    for nome in sorted({esfera(linha) for linha in unicos}):
        grupo = [linha for linha in unicos if esfera(linha) == nome]
        por_esfera[nome] = {"contratacoes": len(grupo), "parcela": proporcao(len(grupo), len(unicos)),
                            "vindas_do_compras_gov": proporcao(sum(1 for linha in grupo if origem(linha) == ORIGEM_COMPRAS),
                                                               len(grupo))}
    municipios = {cobertura_municipal.municipio(linha) for linha in unicos if esfera(linha) == "municipal"} - {None}

    # 6. Itens de contratações sorteadas.
    sorteadas = itens_das_sorteadas(m, unicos)
    itens, sem_itens = [], 0
    for linha, lista in sorteadas:
        sem_itens += 0 if lista else 1
        for item in lista:
            itens.append({"origem_compras_gov": origem(linha) == ORIGEM_COMPRAS, "esfera": esfera(linha), **item})

    def preenchimento(grupo: list[dict]) -> dict:
        def tem(campo):
            return proporcao(sum(1 for item in grupo if item.get(campo) not in (None, "", [])), len(grupo))
        return {"itens": len(grupo), "catalogoCodigoItem": tem("catalogoCodigoItem"), "ncmNbsCodigo": tem("ncmNbsCodigo"),
                "unidadeMedida": tem("unidadeMedida"), "valorUnitarioEstimado": tem("valorUnitarioEstimado"),
                "com_resultado": proporcao(sum(1 for item in grupo if item.get("temResultado")), len(grupo)),
                "material": proporcao(sum(1 for item in grupo if item.get("materialOuServico") == "M"), len(grupo))}

    gravar("m08_pncp", __doc__.splitlines()[0], m, {
        "tipo": "totais por dia: contagem; esferas, origem e itens: amostra por conglomerado de três dias",
        "user_agent_do_projeto_aceito": True,
        "dias": dias,
        "pncp_contratacoes_por_dia": {dia: sum(total for chave, total in registros.items() if chave.startswith(dia))
                                      for dia in dias},
        "pncp_por_modalidade_nos_tres_dias": {
            nomes[modalidade]: sum(total for chave, total in registros.items() if chave.endswith(f"|{modalidade}"))
            for modalidade in sorted(nomes)},
        "compras_gov_contratacoes_por_dia": compras_gov_por_dia,
        "razao_compras_gov_sobre_pncp_por_dia": {
            dia: proporcao(compras_gov_por_dia[dia]["contratacoes"],
                           sum(total for chave, total in registros.items() if chave.startswith(dia)))
            if compras_gov_por_dia[dia]["consulta_completa"] else None for dia in dias},
        "amostra_pncp": {
            "paginas": PAGINAS, "linhas": len(amostra), "contratacoes_distintas": len(unicos),
            "por_esfera": por_esfera,
            "municipios_distintos_na_esfera_municipal": len(municipios),
            "sistemas_de_origem_distintos": len({origem(linha) for linha in unicos}),
            "dez_maiores_sistemas_de_origem": [{"sistema": nome, "contratacoes": quantidade,
                                                "parcela": proporcao(quantidade, len(unicos))}
                                               for nome, quantidade in Counter(map(origem, unicos)).most_common(10)],
            "registro_de_precos": proporcao(sum(1 for linha in unicos if linha.get("srp")), len(unicos)),
        },
        "sobreposicao": {
            "consulta_completa": completa,
            "pncp_com_origem_compras_gov": len(da_origem),
            "com_origem_compras_gov_encontradas_la": proporcao(
                sum(1 for linha in da_origem if linha["numeroControlePNCP"] in compras_gov), len(da_origem)) if completa else None,
            "pncp_de_outros_sistemas": len(de_fora),
            "de_outros_sistemas_encontradas_no_compras_gov": sum(
                1 for linha in de_fora if linha["numeroControlePNCP"] in compras_gov) if completa else None,
            "compras_gov_nos_tres_dias": len(compras_gov),
        },
        "cobertura_municipal_na_amostra": cobertura_municipal.medir(
            amostra, sorteadas, compras_gov, compras_gov_por_dia, ORIGEM_COMPRAS, MODALIDADES),
        "itens_no_pncp": {
            "contratacoes_sorteadas": len(sorteadas), "sem_itens_na_resposta": sem_itens,
            "todos": preenchimento(itens),
            "origem_compras_gov": preenchimento([item for item in itens if item["origem_compras_gov"]]),
            "outros_sistemas": preenchimento([item for item in itens if not item["origem_compras_gov"]]),
            "campos_do_item": sorted({campo for item in itens[:200] for campo in item} - {"origem_compras_gov", "esfera"}),
        },
    })


if __name__ == "__main__":
    main()
