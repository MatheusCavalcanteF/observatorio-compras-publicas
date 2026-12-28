"""Confere uma seleção de preços com os itens de compra, sem expor os registros."""
import argparse
import json
from collections import Counter, defaultdict
from itertools import product
from random import Random

from investigacao import m13_causas_de_valor_atipico as m13
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import m17_verificacao_de_unidade as m17
from investigacao.comum import Medicao
from observatorio import precos

REGIOES = {"N": "AC AM AP PA RO RR TO", "NE": "AL BA CE MA PB PE PI RN SE", "CO": "DF GO MS MT", "SE": "ES MG RJ SP", "S": "PR RS SC"}
REGIAO = {uf: nome for nome, ufs in REGIOES.items() for uf in ufs.split()}
FAIXAS = ("1-19", "20-119", "120+")
TIPOS = ("simples", "completa", "ambígua")
SEMENTE = 2712


def tipo(linha):
    if precos.embalagem_ambigua(linha):
        return "ambígua"
    return "completa" if linha["capacidade"] and linha["unidade"].count(" ") >= 2 else "simples"


def motivo(linha):
    if linha["motivo_da_unidade"]:
        return linha["motivo_da_unidade"]
    return {True: "só atípico", False: "controle", None: "fora"}[linha["valor_atipico"]]


def selecionar(linhas, causas):
    """Uma compra por região, volume e embalagem disponíveis. Nunca repetir a unidade compradora."""
    tamanhos = Counter((l["codigo"], l["unidade"]) for l in linhas)
    grupos = defaultdict(list)
    for l in linhas:
        if (l["item"], l["preco"]) in causas or not l["uasg"] or l["uf"] not in REGIAO:
            continue
        if l["criterio"] == precos.PRECO_UNITARIO and l["preco"]:
            n = tamanhos[l["codigo"], l["unidade"]]
            grupos[REGIAO[l["uf"]], FAIXAS[int(n >= 20) + int(n >= 120)], tipo(l)].append(l)
    gerador, usados, amostra = Random(SEMENTE), set(), []

    def sortear(candidatos):
        por_codigo = defaultdict(list)
        for linha in candidatos:
            if linha["uasg"] not in usados:
                por_codigo[linha["codigo"]].append(linha)
        if por_codigo:
            linha = gerador.choice(por_codigo[gerador.choice(sorted(por_codigo))])
            usados.add(linha["uasg"])
            amostra.append(linha)

    celulas = list(product(REGIOES, FAIXAS, TIPOS))
    for chave in sorted(celulas, key=lambda c: len(grupos[c])):
        sortear(grupos[chave])
    for aviso in (precos.PECA, precos.LOTE, "só atípico"):
        for _ in range(3):
            sortear(l for c in celulas for l in grupos[c] if motivo(l) == aviso)
    return amostra


def conferir(m, registros, amostra):
    contagem = defaultdict(Counter)
    for linha in amostra:
        original = m13.registro_original(m, registros[linha["registro"]])
        valor = original["valor_unitario_resultado"] if original else None
        situacao = "ambíguo ou ausente" if not original else "sem valor" if valor is None else "igual" if valor == linha["preco"] else "diferente"
        contagem[motivo(linha)][situacao] += 1
    return {"registros": len(amostra), "codigos": len({l["codigo"] for l in amostra}), "classes": len({l["classe"] for l in amostra}),
            "por_regiao": Counter(REGIAO[l["uf"]] for l in amostra), "embalagens": Counter(map(tipo, amostra)), "por_motivo": contagem}


def main():
    leitor = argparse.ArgumentParser(description=__doc__)
    leitor.add_argument("passo", choices=["baixar", "medir"])
    m = Medicao() if leitor.parse_args().passo == "baixar" else m16.medicao_sem_rede()
    registros = precos.juntar(lote for _, lote in m16.ler_lotes(m16.medicao_sem_rede()))["registros"]
    causas = m17.ler_causas(m17.LEITURA.read_text(encoding="utf-8-sig"))
    resultado = conferir(m, registros, selecionar(precos.tratar(registros), causas))
    print(json.dumps({**m.resumo(), **resultado}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
