"""Atualiza as parcelas das medições 17, 21 e 22 que dependem das embalagens dos materiais.

Usa a seleção das medições 5 e 6. O passo medir lê só o cache. Não altera os resultados históricos.
"""
import argparse
import json

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import m17_verificacao_de_unidade as m17
from investigacao import m21_sancoes_fornecedores as m21
from investigacao import m22_servicos_e_referencias as m22
from investigacao.comum import Medicao
from observatorio import fornecedores, precos


def medir(registros: dict, causas: dict) -> dict:
    linhas = precos.tratar(registros)
    unidade = m17.medir(linhas, causas)
    # A fatia sobre todos independe de quem tem nome. Sem cadastro não estimamos a fatia visível.
    numeros = fornecedores.aplicar(linhas, registros).de_registro
    concentracao = m21.medir_concentracao(linhas, numeros)
    materiais = m22.resumir_materiais(linhas)
    if not (unidade["populacao"]["precos_avaliados"] == concentracao["registros_nos_grupos"]
            and unidade["populacao"]["grupos_avaliados"] == materiais["grupos_com_20_precos_ou_mais"]):
        raise RuntimeError("Populações diferentes para os grupos de materiais")
    return {"fora_das_estatisticas": precos.fora_das_estatisticas(linhas), "unidade": unidade,
            "maior_fornecedor_sobre_todos": {tipo: concentracao[tipo]["maior_de_verdade"]
                                             for tipo in ("por_numero_de_registros", "por_valor")},
            "materiais": materiais}


def main():
    leitor = argparse.ArgumentParser(description=__doc__)
    leitor.add_argument("passo", choices=["baixar", "medir"])
    if leitor.parse_args().passo == "baixar":
        m = Medicao()
        m16.ler_lotes(m)
        print(json.dumps(m.resumo()))
        return
    m = m16.medicao_sem_rede()
    registros = precos.juntar(lote for _, lote in m16.ler_lotes(m))["registros"]
    causas = m17.ler_causas(m17.LEITURA.read_text(encoding="utf-8-sig"))
    print(json.dumps({**m.resumo(), **medir(registros, causas)}, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
