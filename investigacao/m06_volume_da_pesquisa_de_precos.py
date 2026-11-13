"""Medição 6: tamanho do catálogo de materiais e volume da pesquisa de preços.

A pesquisa de preços só aceita consulta por código de item ou por padrão descritivo (PDM).
Para estimar quantos registros de preço existem ao todo, PDMS_SORTEADOS padrões ativos são
sorteados com a mesma chance e a API informa o total de registros de cada um.

Limitação: a distribuição é muito desigual (poucos PDMs concentram quase tudo), então a
estimativa do total tem intervalo largo. Serve para ordem de grandeza, não para orçamento
fino. O intervalo de 95% reamostra os PDMs sorteados.

Rodar: python -m investigacao.m06_volume_da_pesquisa_de_precos
"""
from __future__ import annotations

from collections import Counter

from investigacao import estatistica
from investigacao.amostra import SEMENTE, gerador
from investigacao.comum import COMPRAS, PRECO_MATERIAL, Medicao, baixar_pdms, gravar

PDMS_SORTEADOS = 60


def main() -> None:
    m = Medicao()
    pdms = baixar_pdms(m)
    ativos = sorted((pdm for pdm in pdms if pdm.get("statusPdm")), key=lambda pdm: pdm["codigoPdm"])
    sorteados = sorted(gerador(SEMENTE, "pdms").sample(ativos, PDMS_SORTEADOS), key=lambda pdm: pdm["codigoPdm"])
    linhas = []
    for pdm in sorteados:
        resposta = m.obter(PRECO_MATERIAL, {"tipo": "codigoPdm", "codigo": pdm["codigoPdm"],
                                            "pagina": 1, "tamanhoPagina": 10})
        total = int(resposta.json()["totalRegistros"]) if resposta.status == 200 else None
        linhas.append({"pdm": pdm["codigoPdm"], "classe": pdm["codigoClasse"], "registros": total,
                       "status": resposta.status, "segundos": resposta.segundos})
    totais = sorted(linha["registros"] for linha in linhas if linha["registros"] is not None)
    media = sum(totais) / len(totais)
    sorteio = gerador(SEMENTE, "pdms-intervalo")
    medias = sorted(sum(sorteio.choices(totais, k=len(totais))) / len(totais) for _ in range(2000))
    paginas = sum(-(-total // 500) for total in totais) / len(totais)
    requisicoes = sum(max(1, -(-total // 500)) for total in totais) / len(totais)

    gravar("m06_volume_da_pesquisa_de_precos", __doc__.splitlines()[0], m, {
        "tipo": "catálogo: contagem total; registros de preço: estimativa por amostra de PDMs",
        "catalogo": {
            "itens": m.contar(COMPRAS + "/modulo-material/4_consultarItemMaterial", {}),
            "pdms": len(pdms), "pdms_ativos": len(ativos),
            "classes": len({pdm["codigoClasse"] for pdm in pdms}),
            "grupos": len({pdm["codigoGrupo"] for pdm in pdms}),
            "dez_classes_com_mais_pdms_ativos": [
                {"classe": classe, "pdms": quantidade}
                for classe, quantidade in Counter(pdm["codigoClasse"] for pdm in ativos).most_common(10)],
        },
        "amostra_de_pdms": {
            "sorteados": len(sorteados), "respondidos": len(totais),
            "sem_nenhum_registro": sum(1 for total in totais if total == 0),
            "registros_por_pdm": {"mediana": estatistica.quantil(totais, 0.5), "q3": estatistica.quantil(totais, 0.75),
                                  "p90": estatistica.quantil(totais, 0.9), "maximo": totais[-1], "media": round(media, 1)},
            "maior_pdm_parcela_da_soma": round(totais[-1] / sum(totais), 3) if sum(totais) else None,
            "paginas_de_500_por_pdm_media": round(paginas, 2),
        },
        "estimativa_para_todos_os_pdms_ativos": {
            "registros": round(media * len(ativos)),
            "ic95": [round(medias[49] * len(ativos)), round(medias[1949] * len(ativos))],
            "requisicoes_para_baixar_tudo": round(requisicoes * len(ativos)),
            "observacao": "PDM sem registro ainda custa uma requisição; por isso o mínimo de uma por PDM",
        },
        "pdms": linhas,
    })


if __name__ == "__main__":
    main()
