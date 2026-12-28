"""Medição 17: quantos preços a verificação de unidade marca e o que ela alcança e deixa passar.

População: os registros da pesquisa de preços que as medições 5 e 6 deixaram no cache, um por
`idItemCompra`. A regra só avalia compra de critério confirmado como preço unitário, com preço acima
de zero, sem ambiguidade de embalagem, em grupo de mesmo código e mesma unidade com pelo menos 20 preços. As parcelas só descrevem
a carga do cache.

Regra (`observatorio/precos.py`), em duas partes:

- peça: a unidade é uma embalagem, o preço fica bem abaixo da mediana do grupo e, multiplicado pela
  capacidade, cai perto dela;
- lote: quantidade 1 com preço de muitas vezes a mediana.

Outros limites: um limite muda de cada vez e os outros ficam como na regra. Mostra quanto a contagem
depende de cada escolha.

Comparação com a leitura da medição 13: os 56 preços lidos no registro original já têm uma causa
gravada. A tabela separa os que saíram da avaliação e diz quantos de cada causa a regra marca. Dois cuidados. Os 56 foram sorteados entre
os valores atípicos, então não dizem quantos dos outros preços marcados têm mesmo a unidade trocada.
E os limites foram escolhidos com essa leitura à vista, então a comparação descreve a regra, não a
valida: para isso é preciso ler registros marcados que ainda não foram lidos.

Dos preços de causa "unidade" que a regra não alcança, o script conta os que estão acima e os que
estão abaixo da mediana do grupo.

Não usa rede: registro que falta no cache interrompe a medição.

Rodar: python -m investigacao.m17_verificacao_de_unidade
"""
from __future__ import annotations

import csv
import io
import sys
from collections import Counter

from investigacao import estatistica
from investigacao.comum import PASTA_RESULTADOS, gravar, proporcao
from investigacao.estatistica import MINIMO_PARA_REGRA
from investigacao.m13_causas_de_valor_atipico import CAUSAS_POSSIVEIS, UNIDADE
from investigacao.m16_fornecedores_da_pesquisa_de_precos import ler_lotes, medicao_sem_rede
from observatorio import precos

LEITURA = PASTA_RESULTADOS / "m13_causas_de_valor_atipico.csv"
NAO_MARCADO = "não marcado"

REGRA = {"tolerancia": precos.TOLERANCIA_DA_EMBALAGEM, "maximo_da_peca": precos.PRECO_MAXIMO_DA_PECA,
         "vezes_do_lote": precos.VEZES_DO_LOTE}
OUTROS_LIMITES = {"tolerancia": (1.2, 2.0), "maximo_da_peca": (0.25, 0.75), "vezes_do_lote": (5.0, 20.0)}


def avaliados(linhas: list[dict]) -> list[tuple[dict, float]]:
    """As linhas que a regra avalia, cada uma com a mediana do grupo dela."""
    saida = []
    for grupo in precos.por_grupo(linhas).values():
        comparaveis = [linha for linha in grupo if precos.comparavel(linha)]
        if len(comparaveis) >= MINIMO_PARA_REGRA:
            mediana = estatistica.resumo([linha["preco"] for linha in comparaveis])["mediana"]
            saida += [(linha, mediana) for linha in comparaveis]
    return saida


def motivo(linha: dict, mediana: float, limites: dict) -> str:
    return precos.motivo_da_unidade(linha["preco"], linha["quantidade"], linha["capacidade"], mediana, **limites) or NAO_MARCADO


def ler_causas(texto: str) -> dict[tuple[str, float], str]:
    """Causa por (item da compra, preço), da tabela da medição 13."""
    causas = {}
    for linha in csv.DictReader(io.StringIO(texto), delimiter=";"):
        chave = (linha["id_compra_item"], float(linha["preco_unitario"]))
        if chave in causas or linha["causa"] not in CAUSAS_POSSIVEIS:
            raise RuntimeError(f"Linha repetida ou causa fora da lista na medição 13: {chave[0]}")
        causas[chave] = linha["causa"]
    return causas


def juntar_causas(pares: list[tuple[dict, float]], causas: dict) -> list[tuple[dict, float, str]]:
    """Cada preço lido com a linha dele. O item pode ter mais de um fornecedor; o preço desempata."""
    achados = [(linha, mediana, causas[(linha["item"], linha["preco"])]) for linha, mediana in pares
               if (linha["item"], linha["preco"]) in causas]
    if len(achados) != len(causas):
        raise RuntimeError(f"{len(causas)} preços lidos na medição 13 e {len(achados)} registros avaliados com eles")
    return achados


def contar(pares, lidos, limites: dict) -> dict:
    """Quantos preços a regra marca com estes limites e quantos dos lidos, por causa."""
    motivos = Counter(motivo(linha, mediana, limites) for linha, mediana in pares)
    marcados = sum(n for nome, n in motivos.items() if nome != NAO_MARCADO)
    por_causa = Counter(causa for linha, mediana, causa in lidos if motivo(linha, mediana, limites) != NAO_MARCADO)
    return {"limites": limites, "marcados": marcados, "parcela": proporcao(marcados, len(pares)),
            "peca": motivos[precos.PECA], "lote": motivos[precos.LOTE],
            "lidos_marcados_por_causa": {causa: por_causa[causa] for causa in CAUSAS_POSSIVEIS if por_causa[causa]}}


def comparar_com_a_leitura(lidos) -> dict:
    por_causa = {}
    for causa in CAUSAS_POSSIVEIS:
        motivos = Counter(motivo(linha, mediana, REGRA) for linha, mediana, c in lidos if c == causa)
        if motivos:
            por_causa[causa] = {"lidos": sum(motivos.values()), "peca": motivos[precos.PECA], "lote": motivos[precos.LOTE],
                                "nao_marcados": motivos[NAO_MARCADO]}
    fora = [(linha, mediana) for linha, mediana, causa in lidos
            if causa == UNIDADE and motivo(linha, mediana, REGRA) == NAO_MARCADO]
    return {"precos_lidos": len(lidos), "por_causa": por_causa,
            "causa_unidade_nao_marcados": {
                "acima_da_mediana": sum(1 for linha, mediana in fora if linha["preco"] > mediana),
                "abaixo_da_mediana": sum(1 for linha, mediana in fora if linha["preco"] < mediana)}}


def medir(linhas: list[dict], causas: dict) -> dict:
    pares = avaliados(linhas)
    # A fonte pode ter mudado desde a leitura. Uma duplicata não pode compensar uma ausência.
    encontrados = Counter((linha["item"], linha["preco"]) for linha in linhas)
    if any(encontrados[chave] != 1 for chave in causas):
        raise RuntimeError("Preço da medição 13 ausente ou repetido na carga")
    avaliadas = {(linha["item"], linha["preco"]) for linha, _ in pares}
    excluidas = causas.keys() - avaliadas
    fora = Counter(precos.motivo_de_fora(linha) or "grupo abaixo do mínimo" for linha in linhas
                   if (linha["item"], linha["preco"]) in excluidas)
    lidos = juntar_causas(pares, {chave: causa for chave, causa in causas.items() if chave in avaliadas})
    marcadas = [linha for linha, mediana in pares if motivo(linha, mediana, REGRA) != NAO_MARCADO]
    if len(marcadas) != sum(1 for linha in linhas if linha["unidade_a_conferir"]):
        raise RuntimeError("A contagem não bate com a marca gravada pelo tratamento")
    return {
        "populacao": {"registros": len(linhas), "precos_avaliados": len(pares),
                      "grupos_avaliados": len({(linha["codigo"], linha["unidade"]) for linha, _ in pares})},
        "regra": contar(pares, lidos, REGRA),
        "marcados_que_tambem_sao_valor_atipico": sum(1 for linha in marcadas if linha["valor_atipico"]),
        "valores_atipicos": sum(1 for linha, _ in pares if linha["valor_atipico"]),
        "outros_limites": [contar(pares, lidos, {**REGRA, nome: valor})
                           for nome, valores in OUTROS_LIMITES.items() for valor in valores],
        "leitura_da_medicao_13": {"total_original": len(causas), "fora_da_avaliacao": dict(fora), **comparar_com_a_leitura(lidos)},
    }


def main() -> None:
    m = medicao_sem_rede()
    linhas = precos.tratar(precos.juntar(registros for _, registros in ler_lotes(m))["registros"])
    resultado = medir(linhas, ler_causas(LEITURA.read_text(encoding="utf-8-sig")))
    gravar("m17_verificacao_de_unidade", __doc__.splitlines()[0], m,
           {"tipo": "contagem na carga do cache e comparação com a leitura da medição 13", **resultado})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
