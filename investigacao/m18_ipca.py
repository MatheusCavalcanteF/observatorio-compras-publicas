"""Medição 18: a série do número-índice do IPCA na API de agregados do IBGE.

Fonte: agregado 1737, variável 2266 (número-índice, dezembro de 1993 = 100), Brasil. É a API oficial do IBGE, gratuita e
sem chave. São quatro consultas: os metadados, a lista de períodos com a data de cada publicação, a série inteira do
número-índice e a da variação mensal (variável 63), que serve para conferir.

O que se confere:

- a série é contínua, sem mês faltando nem repetido, e o último mês é o mesmo nos dois lados;
- dezembro de 1993 vale 100, e a maior e a menor razão entre meses seguidos dizem que salto é normal na série;
- a razão entre dois meses seguidos do número-índice, arredondada em duas casas, é a variação mensal que o IBGE publica;
- a inflação de dezembro a dezembro bate com a que o IBGE anunciou em cada ano de ANUAIS;
- o que a correção perde quando, em vez do número-índice, multiplica as variações arredondadas.

A API às vezes responde comprimida em gzip sem que o pedido aceite isso: `json_de` lê as duas formas, e o resultado diz quais
respostas vieram assim. O tempo de resposta e o tamanho são os desta coleta. A defasagem é a diferença entre o último dia do mês e a data em que a
fonte diz que o publicou.

Rodar: python -m investigacao.m18_ipca
"""
from __future__ import annotations

import calendar
import gzip
import json
import re
from datetime import date, datetime

from investigacao import estatistica
from investigacao.coleta import Resposta
from investigacao.comum import Medicao, gravar

AGREGADO = "https://servicodados.ibge.gov.br/api/v3/agregados/1737"
NUMERO_INDICE, VARIACAO_MENSAL = "2266", "63"
# Inflação do ano, em %, como o IBGE anunciou em janeiro do ano seguinte.
ANUAIS = {"2021": 10.06, "2022": 5.79, "2023": 4.62, "2024": 4.83}
INICIO_DO_ACERVO = "2021-01"  # a compra mais antiga da pesquisa de preços é de 2021
ASSINATURA_DO_GZIP = bytes((0x1F, 0x8B))


def endereco(variavel: str, periodos: str = "all") -> str:
    return f"{AGREGADO}/periodos/{periodos}/variaveis/{variavel}?localidades=N1[all]"


def comprimida(resposta: Resposta) -> bool:
    return resposta.corpo.startswith(ASSINATURA_DO_GZIP)


def json_de(resposta: Resposta):
    if resposta.status != 200:
        raise RuntimeError(f"Resposta {resposta.status} em {resposta.url}")
    return json.loads(gzip.decompress(resposta.corpo) if comprimida(resposta) else resposta.corpo)


def meses_entre(primeiro: str, ultimo: str) -> list[str]:
    ano, mes, lista = int(primeiro[:4]), int(primeiro[5:7]), []
    while f"{ano:04d}-{mes:02d}" <= ultimo:
        lista.append(f"{ano:04d}-{mes:02d}")
        ano, mes = (ano, mes + 1) if mes < 12 else (ano + 1, 1)
    return lista


def serie_de(corpo: list) -> dict[str, str]:
    """Mês para o texto do valor, como a fonte o escreve."""
    (variavel,), = [corpo]
    (resultado,), = [variavel["resultados"]]
    (serie,), = [resultado["series"]]
    return {f"{periodo[:4]}-{periodo[4:]}": valor for periodo, valor in serie["serie"].items()}


def publicado_em(modificacao: str) -> date:
    return datetime.strptime(modificacao, "%d/%m/%Y").date()


def main() -> None:
    m = Medicao()
    pedidos = {"metadados": f"{AGREGADO}/metadados", "periodos": f"{AGREGADO}/periodos", "numero_indice": endereco(NUMERO_INDICE),
               "variacao_mensal": endereco(VARIACAO_MENSAL)}
    respostas = {nome: m.obter(url) for nome, url in pedidos.items()}
    resposta, metadados, periodos = respostas["numero_indice"], json_de(respostas["metadados"]), json_de(respostas["periodos"])
    indice, variacao = (serie_de(json_de(respostas[nome])) for nome in ("numero_indice", "variacao_mensal"))

    meses = sorted(indice)
    numeros = {mes: float(valor) for mes, valor in indice.items()}
    com_variacao = [mes for mes in meses if re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", variacao.get(mes, ""))]
    diferencas = []
    for anterior, mes in zip(meses, meses[1:]):
        if mes in com_variacao:
            calculada = (numeros[mes] / numeros[anterior] - 1) * 100
            diferencas.append((round(abs(calculada - float(variacao[mes])), 4), mes))
    encadeado = 1.0
    desde = [mes for mes in meses if mes > INICIO_DO_ACERVO]
    for mes in desde:
        encadeado *= 1 + float(variacao[mes]) / 100
    pelo_indice = numeros[meses[-1]] / numeros[INICIO_DO_ACERVO]

    datas = {f'{p["id"][:4]}-{p["id"][4:]}': publicado_em(p["modificacao"]) for p in periodos}
    ultimos = meses[-12:]
    atrasos = {mes: (datas[mes] - date(int(mes[:4]), int(mes[5:]), calendar.monthrange(int(mes[:4]), int(mes[5:]))[1])).days
               for mes in ultimos}
    gravar("m18_ipca", __doc__.splitlines()[0], m, {
        "tipo": "contagem da série inteira",
        "endereco": endereco(NUMERO_INDICE), "status": resposta.status, "bytes": len(resposta.corpo), "segundos": resposta.segundos,
        "comprimidas_sem_pedir": [nome for nome, r in respostas.items() if comprimida(r)],
        "tipo_do_conteudo": resposta.cabecalhos.get("content-type") or resposta.cabecalhos.get("Content-Type"),
        "agregado": {campo: metadados.get(campo) for campo in ("id", "nome", "pesquisa", "periodicidade")},
        "variavel": next(({campo: v.get(campo) for campo in ("id", "nome", "unidade")} for v in metadados.get("variaveis", [])
                          if str(v["id"]) == NUMERO_INDICE), None),
        "meses": len(meses), "primeiro_mes": meses[0], "ultimo_mes": meses[-1], "continua": meses == meses_entre(meses[0], meses[-1]),
        "valores_que_nao_sao_numero": sum(1 for valor in indice.values() if not re.fullmatch(r"[0-9]+(\.[0-9]+)?", valor)),
        "indice_da_base": indice["1993-12"],
        "maior_salto": dict(zip(("razao", "mes"), max((round(numeros[b] / numeros[a], 4), b) for a, b in zip(meses, meses[1:])))),
        "menor_salto": dict(zip(("razao", "mes"), min((round(numeros[b] / numeros[a], 4), b) for a, b in zip(meses, meses[1:])))),
        "indice_do_primeiro_mes": indice[meses[0]], "indice_dos_ultimos": {mes: indice[mes] for mes in meses[-3:]},
        "periodos_na_lista": len(periodos), "ultimo_periodo_na_lista": max(datas),
        "variacao_mensal": {
            "meses_comparados": len(diferencas), "maior_diferenca_em_pontos": max(diferencas)[0], "mes_da_maior": max(diferencas)[1],
            "diferentes_com_duas_casas": sum(
                1 for anterior, mes in zip(meses, meses[1:]) if mes in com_variacao
                and round((numeros[mes] / numeros[anterior] - 1) * 100 + 1e-9, 2) != float(variacao[mes])),
            "diferentes_desde_o_inicio_do_acervo": sum(
                1 for anterior, mes in zip(meses, meses[1:]) if mes in com_variacao and mes > INICIO_DO_ACERVO
                and round((numeros[mes] / numeros[anterior] - 1) * 100 + 1e-9, 2) != float(variacao[mes]))},
        "inflacao_do_ano": {ano: {"calculada": round((numeros[f"{ano}-12"] / numeros[f"{int(ano) - 1}-12"] - 1) * 100, 2), "anunciada": anunciada}
                            for ano, anunciada in ANUAIS.items()},
        "desde_o_inicio_do_acervo": {
            "de": INICIO_DO_ACERVO, "ate": meses[-1], "fator_pelo_indice": round(pelo_indice, 6), "fator_pelas_variacoes": round(encadeado, 6),
            "diferenca_em_pontos": round((encadeado - pelo_indice) * 100, 4)},
        "publicacao": {"dias_depois_do_fim_do_mes": atrasos, "mediana": estatistica.quantil(sorted(atrasos.values()), 0.5)},
    })


if __name__ == "__main__":
    main()
