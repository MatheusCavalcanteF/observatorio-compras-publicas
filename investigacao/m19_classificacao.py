"""Medição 19: classe de material inferida pela descrição, contra a classe informada pelo órgão.

Mede `observatorio/classificar.py` com os itens da medição 3 que têm código, todos incluídos antes de 18/04/2026. Nada usa a rede: as
respostas vêm do cache, e um pedido que não esteja lá para a medição.

Alvo: a classe de material. O PDM tem exemplos de menos, e serviço com código só traz o grupo.

O que a base permite medir, e o que não permite
-----------------------------------------------
Item com código traz o texto do próprio catálogo: o nome do PDM no campo curto, e o nome com as características no longo. Acertar a classe
nesse texto é quase uma consulta. Por isso cada item é medido em três formas:

- "nome curto": o campo curto, como veio;
- "texto longo": nome e características, a forma em que o Compras.gov.br publica a maior parte dos itens sem código;
- "sem o nome": o texto longo sem nenhuma palavra do nome do PDM, com a pontuação que sobra. É um substituto pessimista da descrição
  escrita à mão, não uma amostra dela.

Texto livre com classe conhecida quase não existe no cache. Duas bases pequenas servem de conferência, fora da escolha: itens que o módulo
de contratações publica sem código e que a pesquisa de preços traz com classe, e itens do PNCP de outros sistemas com código do catálogo.

Divisão
-------
Por compra: todos os itens dela ficam na mesma parte, e compras com o mesmo número de controle do PNCP contam como uma só. A parte sai de um
resumo da chave com a semente, então não depende da ordem nem dos outros itens. Treino monta o modelo, validação escolhe, e o teste só é lido
depois da escolha.

O mesmo texto de catálogo aparece em compras diferentes, e isso não é erro da divisão: é como a fonte escreve. O resultado
separa os itens com texto, PDM e unidade compradora que o treino não viu.

Regras comparadas
-----------------
- "so_consulta": o nome exato do catálogo, sem mais nada;
- "so_semelhanca": a semelhança de texto, sem a consulta;
- "combinada": a consulta e, onde ela não responde, a semelhança. É a de `classificar.py`.

Escolha
-------
Fontes do modelo, peso da posição, confiança mínima e margem mínima, só com a validação: a combinação de maior cobertura média entre as que
têm PRECISAO_MINIMA nas três formas do texto. A conta é feita para a semelhança sozinha e, de novo, para a regra combinada, que é a que vale:
os limites de uma não servem para a outra.

A consulta também é comparada, na validação e no teste, com a versão solta dela, que aceita o nome sem exigir que ele termine num limite.

O teste foi lido pela primeira vez na versão desta medição que só tinha a semelhança. A consulta foi desenhada depois, com o treino e a
validação, mas a ideia de usá-la veio de um número do teste. Os resultados daqui não são os de um teste nunca visto.

O modelo avaliado fica em `dados/derivado/modelo_classificacao.json`, fora do Git. Os tempos e a memória são os da máquina que rodou.

Conferência à mão
-----------------
O texto livre só se mede com alguém lendo. `planilha` grava um CSV com os materiais sem código que outros sistemas publicaram no PNCP e a
classe sugerida; `avaliar` lê o arquivo preenchido e devolve só contagens. Ele traz a descrição como a fonte a publicou, que pode citar
pessoas. Por isso só é gravado em `dados/` ou fora de qualquer repositório Git, e nenhuma mensagem mostra o conteúdo dele.

Em `classe_conferida` vai o código da classe certa, NENHUMA quando nenhuma classe de material serve, ou SEM_COMO_SABER. Linha vazia é
linha por conferir. As linhas saem em ordem sorteada, então quem parar no meio ainda terá conferido uma amostra. A sugestão fica à direita das
colunas a preencher: é melhor decidir a classe antes de olhar para ela.

Rodar: python -m investigacao.m19_classificacao
       python -m investigacao.m19_classificacao planilha [--saida dados/conferencia/outros_sistemas.csv]
       python -m investigacao.m19_classificacao avaliar dados/conferencia/outros_sistemas.csv
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import time
import tracemalloc
from collections import Counter, defaultdict
from pathlib import Path
from typing import NamedTuple

from investigacao import estatistica
from investigacao import m03_amostra_itens as m03
from investigacao import m08_pncp as m08
from investigacao import m13_causas_de_valor_atipico as m13
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao.amostra import SEMENTE, gerador, intervalo_por_conglomerado
from investigacao.comum import PASTA_DADOS, Medicao, baixar_pdms, gravar, proporcao
from investigacao.texto import gerar_csv
from observatorio import classificar as c

MODELO = PASTA_DADOS / "derivado" / "modelo_classificacao.json"
PLANILHA = PASTA_DADOS / "conferencia" / "outros_sistemas.csv"
SO_CONSULTA, SO_SEMELHANCA, COMBINADA = "so_consulta", "so_semelhanca", "combinada"
REGRAS = (SO_CONSULTA, SO_SEMELHANCA, COMBINADA)
PARCELAS = {"treino": 0.6, "validacao": 0.2, "teste": 0.2}  # das compras, não dos itens
FORMAS = ("nome curto", "texto longo", "sem o nome")
FORMA_PRINCIPAL = "texto longo"

PRECISAO_MINIMA = 0.95
PESOS_DA_POSICAO = (0.0, 0.05, 0.1, 0.15, 0.2, 0.25)
# Abaixo de meia semelhança não se cogita: a validação só tem texto de catálogo, e o resto do mundo é mais bagunçado.
CONFIANCAS = tuple(passo / 100 for passo in range(50, 100, 5))
MARGENS = (0.01, 0.02, 0.05, 0.1, 0.15, 0.2)
MARGENS_DA_CURVA = (0.01, 0.05, 0.1, 0.2)
CONFIANCAS_DA_CURVA = tuple(passo / 100 for passo in range(10, 100, 5))
SUPORTES = (5, 10, 20, 50)


_COMPRA = re.compile(r"[0-9]{17}")


class Vazamento(RuntimeError):
    """Um item do teste ou da validação apareceria também no treino."""


class Previsao(NamedTuple):
    """`candidatas` são as duas classes mais parecidas, com a semelhança de cada uma; `consultada`, a classe do nome do catálogo, se houver."""
    informada: int
    candidatas: tuple[tuple[int, float], ...]
    compra: str
    consultada: int | None = None


# ---------- divisão ----------

def juntar_compras(itens: list[dict]) -> list[dict]:
    """Compras com o mesmo número de controle do PNCP são a mesma licitação e ficam com uma chave só, a menor."""
    chave, controles = {}, defaultdict(set)
    for item in itens:
        if not (item["controle"] or "").strip():
            raise Vazamento("Compra sem número de controle: não dá para saber se ela é a mesma licitação de outra")
        chave[item["controle"]] = min(chave.get(item["controle"], item["compra"]), item["compra"])
        controles[item["compra"]].add(item["controle"])
    if any(len(varios) > 1 for varios in controles.values()):
        raise Vazamento("Uma compra tem mais de um número de controle")
    return [{**item, "compra": chave[item["controle"]]} for item in itens]


def dividir(itens: list[dict], semente: int = SEMENTE) -> dict[str, list[dict]]:
    """Itens de cada parte. A parte de uma compra só depende da chave dela e da semente."""
    partes = {nome: [] for nome in PARCELAS}
    for item in itens:
        if not item["compra"]:
            raise Vazamento("Item sem a chave da compra: não dá para saber de que lado ele fica")
        resumo = hashlib.sha256(f'{semente}|classificacao|{item["compra"]}'.encode()).digest()
        posicao, limite = int.from_bytes(resumo[:8], "big") / 2 ** 64, 0.0
        for nome, parcela in PARCELAS.items():
            limite += parcela
            if posicao < limite:
                break
        partes[nome].append(item)
    return partes


def conferir_divisao(partes: dict[str, list[dict]]) -> None:
    compras = {nome: {item["compra"] for item in lista} for nome, lista in partes.items()}
    nomes = list(compras)
    for i, um in enumerate(nomes):
        for outro in nomes[i + 1:]:
            if comuns := compras[um] & compras[outro]:
                raise Vazamento(f"{len(comuns)} compra(s) ao mesmo tempo em {um} e {outro}")


# ---------- contas ----------

def _decisoes(previsoes: list[Previsao], confianca: float, margem: float, regra: str = COMBINADA) -> list[tuple[Previsao, int | None]]:
    def classe(previsao: Previsao) -> int | None:
        if regra != SO_SEMELHANCA and previsao.consultada is not None:
            return previsao.consultada
        return None if regra == SO_CONSULTA else c.decidir(list(previsao.candidatas), confianca, margem).classe
    return [(previsao, classe(previsao)) for previsao in previsoes]


def _contar(decisoes: list[tuple[Previsao, int | None]]) -> dict:
    inferidos = [(previsao, classe) for previsao, classe in decisoes if classe is not None]
    acertos = sum(1 for previsao, classe in inferidos if classe == previsao.informada)
    return {"itens": len(decisoes), "inferidos": len(inferidos), "acertos": acertos, "precisao": proporcao(acertos, len(inferidos)),
            "cobertura": proporcao(len(inferidos), len(decisoes))}


def desempenho(previsoes: list[Previsao], confianca: float, margem: float, regra: str = COMBINADA) -> dict:
    """Precisão é acertos sobre inferidos; cobertura, inferidos sobre itens. Sem nenhum inferido, a precisão não existe."""
    return _contar(_decisoes(previsoes, confianca, margem, regra))


def _com_intervalo(decisoes: list[tuple[Previsao, int | None]]) -> dict:
    """O desempenho com o número de compras e o intervalo de 95% da precisão, que reamostra compras inteiras.

    Quando todas as compras têm a mesma taxa de acerto, ou só há uma, reamostrar repete o mesmo número. O intervalo sem largura pareceria
    certeza, e fica de fora.
    """
    por_compra = defaultdict(lambda: [0, 0])
    for previsao, classe in decisoes:
        if classe is not None:
            por_compra[previsao.compra][0] += classe == previsao.informada
            por_compra[previsao.compra][1] += 1
    conta = {"compras": len({previsao.compra for previsao, _ in decisoes}), **_contar(decisoes)}
    if por_compra:
        baixo, alto = intervalo_por_conglomerado([tuple(par) for par in por_compra.values()])
        if baixo < alto:
            conta["ic95_da_precisao"] = [round(baixo, 4), round(alto, 4)]
    return conta


def curva(previsoes: list[Previsao], confiancas=CONFIANCAS_DA_CURVA, margens=MARGENS_DA_CURVA) -> list[dict]:
    return [{"confianca_minima": confianca, "margem_minima": margem,
             **{campo: valor for campo, valor in desempenho(previsoes, confianca, margem).items() if campo != "itens"}}
            for margem in margens for confianca in confiancas]


def por_classe(previsoes: list[Previsao], confianca: float, margem: float, nomes: dict[int, str]) -> list[dict]:
    """Uma linha por classe informada ou atribuída, da que tem mais itens para a que tem menos.

    `precisao_nos_itens_da_classe` olha os itens que são da classe; `precisao_da_atribuicao`, os que o modelo pôs nela.
    """
    decisoes = _decisoes(previsoes, confianca, margem)
    da_classe, atribuidas = defaultdict(list), defaultdict(list)
    for previsao, classe in decisoes:
        da_classe[previsao.informada].append((previsao, classe))
        if classe is not None:
            atribuidas[classe].append(classe == previsao.informada)
    linhas = []
    for classe in sorted(set(da_classe) | set(atribuidas), key=lambda codigo: (-len(da_classe.get(codigo, ())), codigo)):
        conta, atribuidos = _contar(da_classe.get(classe, [])), atribuidas.get(classe, [])
        linhas.append({"classe": classe, "nome": nomes.get(classe), "itens": conta["itens"],
                       "compras": len({previsao.compra for previsao, _ in da_classe.get(classe, ())}), "inferidos": conta["inferidos"],
                       "acertos": conta["acertos"], "cobertura": conta["cobertura"], "precisao_nos_itens_da_classe": conta["precisao"],
                       "atribuidos_a_classe": len(atribuidos), "precisao_da_atribuicao": proporcao(sum(atribuidos), len(atribuidos))})
    return linhas


def classes_por_suporte(linhas: list[dict], minimos=(1, *SUPORTES)) -> dict:
    """Quantas classes vão bem, entre as que têm pelo menos N itens no teste.

    Uma classe pode acertar os itens dela e ainda receber itens das outras. Por isso a conta sai pelos dois lados e pelos dois juntos.
    """
    saida = {}
    for minimo in minimos:
        grupo = [linha for linha in linhas if linha["itens"] >= minimo]
        nos_itens, nas_atribuicoes = ({linha["classe"] for linha in grupo if (linha[campo] or 0) >= PRECISAO_MINIMA}
                                      for campo in ("precisao_nos_itens_da_classe", "precisao_da_atribuicao"))
        saida[f"{minimo}_itens_ou_mais"] = {
            "classes": len(grupo), "sem_nenhuma_inferencia": sum(1 for linha in grupo if not linha["inferidos"]),
            "com_95_ou_mais_nos_itens_da_classe": len(nos_itens), "com_95_ou_mais_nas_atribuicoes": len(nas_atribuicoes),
            "com_95_ou_mais_nas_duas": len(nos_itens & nas_atribuicoes),
            "com_cobertura_abaixo_de_metade": sum(1 for linha in grupo if linha["cobertura"] < 0.5)}
    return saida


def confusoes(previsoes: list[Previsao], confianca: float, margem: float, nomes: dict[int, str], quantas: int = 15) -> list[dict]:
    """Os pares de classes trocadas com mais itens."""
    pares = defaultdict(list)
    for previsao, classe in _decisoes(previsoes, confianca, margem):
        if classe not in (None, previsao.informada):
            pares[(previsao.informada, classe)].append(previsao.compra)
    ordem = sorted(pares.items(), key=lambda par: (-len(par[1]), par[0]))[:quantas]
    return [{"informada": certa, "nome_da_informada": nomes.get(certa), "inferida": errada, "nome_da_inferida": nomes.get(errada),
             "itens": len(compras), "compras": len(set(compras))} for (certa, errada), compras in ordem]


def melhor_limite(por_forma: dict[str, list[Previsao]], precisao_minima: float, confiancas=CONFIANCAS, margens=MARGENS,
                  regra: str = COMBINADA) -> dict | None:
    """O par de limites de maior cobertura média entre os que têm a precisão pedida em todas as formas. No empate, o mais exigente."""
    melhor = None
    for confianca in sorted(confiancas, reverse=True):
        for margem in sorted(margens, reverse=True):
            contas = {forma: desempenho(previsoes, confianca, margem, regra) for forma, previsoes in por_forma.items()}
            if any(conta["precisao"] is None or conta["precisao"] < precisao_minima for conta in contas.values()):
                continue
            media = round(sum(conta["cobertura"] for conta in contas.values()) / len(contas), 4)
            if melhor is None or media > melhor["cobertura_media"]:
                melhor = {"confianca_minima": confianca, "margem_minima": margem, "cobertura_media": media, "por_forma": contas}
    return melhor


# ---------- textos ----------

def sem_o_nome(texto: str, nome: str) -> str:
    """O que sobra do texto sem as palavras do nome do PDM. A pontuação fica, porque é ela que a consulta lê.

    No começo saem também os números e as palavras de ligação do nome. Sobrando na frente, eles impediriam a consulta e esconderiam os
    erros dela.
    """
    palavras, inteiro, resto = set(c.normalizar(nome)), set(c.termos(nome)), []
    for pedaco in texto.split():
        if not palavras & set(c.normalizar(pedaco)) and (resto or not set(c.termos(pedaco)) <= inteiro):
            resto.append(pedaco)
    return " ".join(resto)


def pela_consulta_solta(texto: str, nomes: dict[tuple[str, ...], tuple[int, ...]]) -> int | None:
    """A classe do nome de catálogo mais longo que abre o texto, se for uma só, sem olhar o que vem depois dele."""
    termos = c.termos(texto)
    for tamanho in range(len(termos), 0, -1):
        if classes := nomes.get(termos[:tamanho]):
            return classes[0] if len(classes) == 1 else None
    return None


# ---------- base, só do cache ----------

def ler_itens(m: Medicao) -> tuple[list[dict], list[dict], dict]:
    """Itens da medição 3 com classe de material, itens sem código e o que ficou de fora. Só os campos usados aqui.

    Linha com `idCompra` sem os 17 algarismos não diz de que compra é: o identificador do item vira só o número dele, e itens de compras
    diferentes se misturam. Essas ficam fora. Das linhas de um item, vale a mesma que a medição 3 escolhe.
    """
    linhas, fora = defaultdict(list), Counter()
    for pagina in m03.coletar(m)[3]:
        for bruto in pagina["itens"]:
            if _COMPRA.fullmatch(bruto["idCompra"] or ""):
                linhas[bruto["idCompraItem"]].append(bruto)
            else:
                fora["linhas_sem_a_compra"] += 1
    com_classe, sem_codigo = [], []
    for do_item in linhas.values():
        if len({(bruto["codigoClasse"], bruto["codItemCatalogo"]) for bruto in do_item}) > 1:
            raise RuntimeError("Duas linhas do mesmo item com código diferente")
        bruto = max(do_item, key=lambda linha: (bool(linha.get("temResultado")), linha.get("dataAtualizacaoPncp") or ""))
        material = bruto["materialOuServico"] == "M"
        item = {"id": bruto["idCompraItem"], "compra": bruto["idCompra"], "controle": bruto["numeroControlePNCPCompra"],
                "unidade": bruto["unidadeOrgaoCodigoUnidade"],
                "curta": bruto["descricaoResumida"] or "", "longa": bruto["descricaodetalhada"] or "", "material": material,
                "depois_do_corte": bruto["dataInclusaoPncp"][:10] >= m03.CORTE_DO_CODIGO}
        if bruto["codItemCatalogo"] is None:
            sem_codigo.append(item)
        elif material:
            com_classe.append({**item, "classe": bruto["codigoClasse"], "pdm": bruto["codigoPdm"], "nome_do_pdm": bruto["nomePdm"],
                               "codigo": bruto["codItemCatalogo"]})
        else:
            fora["servicos_com_codigo"] += 1
    return com_classe, sem_codigo, dict(fora)


def formas_do_item(item: dict) -> dict[str, str]:
    return dict(zip(FORMAS, (item["curta"], item["longa"], sem_o_nome(item["longa"], item["nome_do_pdm"]))))


def itens_achados_na_pesquisa(m: Medicao, sem_codigo: list[dict]) -> list[dict]:
    """Itens sem código no módulo de contratações com a classe que a pesquisa de preços informa para o mesmo item da compra."""
    classes = defaultdict(set)
    for registro in m16.ler_registros(m)["registros"].values():
        classes[registro["idCompraItem"]].add(registro["codigoClasse"])
    achados = {item["id"]: {**item, "classe": classes[item["id"]]} for item in sem_codigo if item["material"] and item["id"] in classes}
    populacao = m13.populacao(m)
    for linha in (linha for multiplo in m13.MULTIPLOS for linha in m13.sortear(populacao, multiplo)):
        registro = linha["registro"]
        consulta = {"tipo": "idCompra", "codigo": m13.identificador_da_compra(registro), "idCompraItem": registro["idCompraItem"]}
        for bruto in m13.itens_da_resposta(m, m13.ITEM_POR_ID, consulta):
            if bruto["idCompraItem"] == registro["idCompraItem"] and bruto["codItemCatalogo"] is None:
                achados.setdefault(bruto["idCompraItem"], {"id": bruto["idCompraItem"], "compra": bruto["idCompra"],
                                                           "controle": bruto["numeroControlePNCPCompra"], "curta": bruto["descricaoResumida"] or "",
                                                           "classe": classes[bruto["idCompraItem"]]})
    if any(len(item["classe"]) != 1 for item in achados.values()):
        raise RuntimeError("A pesquisa de preços traz mais de uma classe para o mesmo item")
    return [{**item, "classe": next(iter(item["classe"]))} for item in achados.values()]


def itens_de_outros_sistemas(m: Medicao, classe_do_codigo: dict[int, int]) -> tuple[list[dict], list[dict], int]:
    """Materiais do PNCP publicados por outros sistemas (medição 8): os sem código, os com código de classe conhecida e quantos têm código."""
    _, unicos, _, _ = m08.amostra_de_contratacoes(m, m08.dias_da_medicao())
    sem_codigo, com_classe, com_codigo = [], [], 0
    for contratacao, itens in m08.itens_das_sorteadas(m, unicos):
        if m08.origem(contratacao) == m08.ORIGEM_COMPRAS:
            continue
        for bruto in itens:
            if bruto["materialOuServico"] != "M":
                continue
            codigo = bruto.get("catalogoCodigoItem")
            item = {"compra": contratacao["numeroControlePNCP"], "curta": bruto["descricao"] or "", "numero": bruto["numeroItem"],
                    "unidade": bruto["unidadeMedida"] or "", "codigo_informado": codigo}
            if not c.informado({"catalogoCodigoItem": codigo}):
                sem_codigo.append(item)
                continue
            com_codigo += 1
            numero = re.fullmatch(r"\s*([0-9]+)\s*", str(codigo))
            if numero and int(numero[1]) in classe_do_codigo:
                com_classe.append({**item, "classe": classe_do_codigo[int(numero[1])]})
    return sem_codigo, com_classe, com_codigo


# ---------- medição ----------

def prever(modelo: c.Modelo, itens: list[dict], texto) -> list[Previsao]:
    def consultada(texto_do_item: str) -> int | None:
        consulta = modelo.consultar(texto_do_item)
        return consulta.classes[0] if consulta and len(consulta.classes) == 1 else None
    return [Previsao(item["classe"], tuple(modelo.candidatas(texto(item))), item["compra"], consultada(texto(item))) for item in itens]


def prever_formas(modelo: c.Modelo, itens: list[dict]) -> dict[str, list[Previsao]]:
    return {forma: prever(modelo, itens, lambda item: item["formas"][forma]) for forma in FORMAS}


def exemplos_de(itens: list[dict]) -> list[c.Exemplo]:
    return [c.Exemplo(item[campo], item["classe"], item["compra"]) for item in itens for campo in ("curta", "longa")]


def escolher(treino: list[dict], validacao: list[dict], catalogo: list[tuple[str, int]]) -> tuple[list[dict], dict[str, dict]]:
    """Todas as combinações medidas na validação e a escolhida para a semelhança sozinha e para a regra combinada."""
    fontes = {"itens do treino e catálogo": (exemplos_de(treino), catalogo), "só itens do treino": (exemplos_de(treino), []),
              "só catálogo": ([], catalogo)}
    candidatos = []
    for fonte, (exemplos, nomes) in fontes.items():
        for peso in PESOS_DA_POSICAO:
            modelo = c.treinar(exemplos, nomes, c.Parametros(CONFIANCAS[0], MARGENS[0], peso))
            previsoes = prever_formas(modelo, validacao)
            candidatos.append({"fontes": fonte, "peso_da_posicao": peso, "documentos": len(modelo.documentos),
                               **{regra: melhor_limite(previsoes, PRECISAO_MINIMA, regra=regra) for regra in (SO_SEMELHANCA, COMBINADA)}})
    return candidatos, {regra: max((candidato for candidato in candidatos if candidato[regra]),
                                   key=lambda candidato: candidato[regra]["cobertura_media"]) for regra in (SO_SEMELHANCA, COMBINADA)}


def parametros_de(escolhido: dict, regra: str) -> c.Parametros:
    return c.Parametros(escolhido[regra]["confianca_minima"], escolhido[regra]["margem_minima"], escolhido["peso_da_posicao"])


def consulta_exata_e_solta(modelo: c.Modelo, itens: list[dict]) -> dict:
    """O que muda quando a consulta exige que o nome termine num limite, em cada forma do texto. O resto é igual nas duas."""
    saida = {}
    for forma in FORMAS:
        exata = _decisoes(prever(modelo, itens, lambda item: item["formas"][forma]), 0.0, 0.0, SO_CONSULTA)
        solta = [(previsao, pela_consulta_solta(item["formas"][forma], modelo.classes_do_nome)) for item, (previsao, _) in zip(itens, exata)]
        saida[forma] = {"exata": _contar(exata), "solta": _contar(solta),
                        "so_a_solta_responde": _contar([par for par, (_, da_exata) in zip(solta, exata) if da_exata is None and par[1] is not None])}
    return saida


def comparar(modelos: dict[str, c.Modelo], itens: list[dict], texto) -> dict:
    """As três regras nos mesmos itens. A combinada vai também separada por passo."""
    previsoes = {regra: prever(modelos[regra], itens, texto) for regra in (SO_SEMELHANCA, COMBINADA)}
    previsoes[SO_CONSULTA] = previsoes[COMBINADA]
    contas = {regra: _com_intervalo(_decisoes(previsoes[regra], modelos[regra].parametros.confianca_minima, modelos[regra].parametros.margem_minima,
                                              regra)) for regra in REGRAS}
    sem_consulta = [previsao for previsao in previsoes[COMBINADA] if previsao.consultada is None]
    parametros = modelos[COMBINADA].parametros
    contas["semelhanca_onde_a_consulta_nao_responde"] = _com_intervalo(
        _decisoes(sem_consulta, parametros.confianca_minima, parametros.margem_minima))
    return contas


def alcance(modelos: dict[str, c.Modelo], itens: list[dict]) -> dict:
    """Parte dos itens que cada regra classifica numa população sem classe conhecida. Não diz nada sobre acerto."""
    resultados = [modelos[COMBINADA].classificar(item["curta"]) for item in itens]
    da_semelhanca = modelos[SO_SEMELHANCA]
    limites = da_semelhanca.parametros.confianca_minima, da_semelhanca.parametros.margem_minima
    so_semelhanca = sum(1 for item in itens if c.decidir(da_semelhanca.candidatas(item["curta"]), *limites).classe is not None)
    por_metodo = Counter(resultado.metodo for resultado in resultados if resultado.classe is not None)
    return {"itens": len(itens), "compras": len({item["compra"] for item in itens}),
            SO_CONSULTA: proporcao(por_metodo[c.CONSULTA], len(itens)), SO_SEMELHANCA: proporcao(so_semelhanca, len(itens)),
            COMBINADA: proporcao(sum(por_metodo.values()), len(itens)),
            "recusas_da_combinada": dict(Counter(resultado.motivo for resultado in resultados if resultado.motivo).most_common())}


def por_novidade(teste: list[dict], previsoes: list[Previsao], treino: list[dict], textos: set[tuple[str, ...]],
                 limites: tuple[float, float]) -> dict:
    """O teste separado pelo que o treino já tinha visto. É onde um acerto fácil demais aparece.

    `textos` são os do modelo, com os nomes do catálogo. Um item só é novo se diferir deles numa palavra que o modelo conhece: a que ele
    descartou por vir de uma compra só não faz diferença. O texto do item é sempre o longo, também para a forma "sem o nome", porque a
    pergunta é se a descrição inteira já estava lá. O que sobra sem o nome não coincidiu com nenhum texto do modelo.
    """
    vistos = {"texto": textos, "pdm": {item["pdm"] for item in treino},
              "unidade_compradora": {item["unidade"] for item in treino}}
    conhecidas = {palavra for palavras in textos for palavra in palavras}
    chave = {"texto": lambda item: tuple(palavra for palavra in c.normalizar(item["longa"]) if palavra in conhecidas),
             "pdm": lambda item: item["pdm"], "unidade_compradora": lambda item: item["unidade"]}
    decisoes = _decisoes(previsoes, *limites)
    return {nome: {rotulo: _com_intervalo([decisao for item, decisao in zip(teste, decisoes) if (chave[nome](item) in conjunto) is visto])
                   for rotulo, visto in (("visto_no_treino", True), ("novo", False))} for nome, conjunto in vistos.items()}


def medir_desempenho_da_maquina(treino, catalogo, parametros, itens: list[dict]) -> dict:
    inicio = time.perf_counter()
    modelo = c.treinar(exemplos_de(treino), catalogo, parametros)
    segundos_do_treino = time.perf_counter() - inicio
    c.gravar(modelo, MODELO)
    tracemalloc.start()
    inicio = time.perf_counter()
    lido = c.carregar(MODELO)
    segundos_da_leitura = time.perf_counter() - inicio
    em_uso, pico = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    tempos = []
    for item in itens:
        inicio = time.perf_counter()
        lido.classificar(item["curta"])
        tempos.append((time.perf_counter() - inicio) * 1000)
    tempos.sort()
    return {"segundos_para_treinar": round(segundos_do_treino, 2), "segundos_para_ler_o_arquivo_com_a_memoria_medida": round(segundos_da_leitura, 2),
            "bytes_do_arquivo": MODELO.stat().st_size, "mb_do_modelo_na_memoria": round(em_uso / 1e6, 1),
            "mb_no_pico_da_leitura": round(pico / 1e6, 1),
            "classificacoes": len(tempos), "ms_por_item": {"mediana": round(estatistica.quantil(tempos, 0.5), 2),
                                                           "p95": round(estatistica.quantil(tempos, 0.95), 2), "maximo": round(tempos[-1], 2)}}


def suporte(partes: dict[str, list[dict]], campo: str) -> dict:
    """Em cada parte, quantos valores do campo existem e quantos têm pelo menos N itens."""
    saida = {}
    for nome, lista in partes.items():
        itens = Counter(item[campo] for item in lista)
        saida[nome] = {"distintos": len(itens),
                       **{f"com_{minimo}_itens_ou_mais": sum(1 for n in itens.values() if n >= minimo) for minimo in SUPORTES}}
    return saida


# ---------- conferência à mão ----------

NENHUMA, SEM_COMO_SABER = "nenhuma", "?"
COLUNAS = ("item", "descricao", "unidade", "classe_conferida", "observacao", "classe_sugerida", "nome_da_classe_sugerida", "confianca", "metodo",
           "nome_no_catalogo", "motivo", "versao_modelo")
_CLASSE = re.compile(r"[0-9]{1,5}")
_VERSAO = re.compile(r"[0-9a-f]{16}")


class PlanilhaInvalida(ValueError):
    """O lugar ou o conteúdo da planilha não serve. A mensagem diz a linha e a coluna, nunca o que está escrito."""


def conferir_destino(caminho: Path) -> Path:
    """Só em `dados/`, que não vai para o Git, ou fora do projeto e de qualquer repositório. Arquivo que existe pode ter conferência dentro."""
    caminho, dados = Path(caminho).resolve(), PASTA_DADOS.resolve()
    versionada = caminho.is_relative_to(dados.parent) or any((pasta / ".git").exists() for pasta in caminho.parents)
    if versionada and not caminho.is_relative_to(dados):
        raise PlanilhaInvalida("A planilha traz descrições da fonte e não pode ficar numa pasta versionada: use dados/ ou um lugar fora do "
                               "repositório")
    if caminho.exists():
        raise PlanilhaInvalida("Já existe um arquivo com esse nome, e ele pode ter linhas conferidas: escolha outro nome em --saida")
    return caminho


def linhas_da_planilha(itens: list[dict], modelo: c.Modelo, nomes: dict[int, str]) -> list[list[str]]:
    """Os itens sem código, em ordem sorteada com semente fixa, com a sugestão do modelo. Item com código informado não entra."""
    linhas = []
    for item in sorted(itens, key=lambda item: (item["compra"], item["numero"])):
        anotado = c.anotar({"descricao": item["curta"], "materialOuServico": "M", "catalogoCodigoItem": item["codigo_informado"]}, modelo)
        if c.informado(anotado):
            continue
        classe = anotado["classe_inferida"]
        linhas.append([f'{item["compra"]}#{item["numero"]}', " ".join(item["curta"].split()), " ".join(item["unidade"].split()), "", "",
                       "" if classe is None else str(classe), nomes.get(classe, ""), f'{anotado["confianca"]:.4f}'.replace(".", ","),
                       anotado["metodo"] or "", anotado["nome_no_catalogo"] or "", anotado["motivo"] or "", anotado["versao_modelo"]])
    gerador(SEMENTE, "conferencia").shuffle(linhas)
    return linhas


def gravar_planilha(caminho: Path, linhas: list[list[str]]) -> Path:
    caminho = conferir_destino(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with caminho.open("x", encoding="utf-8-sig", newline="") as saida:  # com a marca que faz a planilha abrir os acentos
        saida.write(gerar_csv(list(COLUNAS), linhas))
    return caminho


def ler_planilha(caminho: Path, classes: set[int]) -> list[dict[str, str]]:
    """As linhas da planilha preenchida. Aceita também o CSV que o Excel regrava sem UTF-8: as colunas lidas aqui não têm acento."""
    try:
        bruto = Path(caminho).read_bytes()
    except OSError:
        raise PlanilhaInvalida("A planilha não pôde ser lida") from None
    try:
        texto = bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = bruto.decode("cp1252", errors="replace")
    leitor = csv.DictReader(io.StringIO(texto, newline=""), delimiter=";")
    if not set(COLUNAS) <= set(leitor.fieldnames or ()):
        raise PlanilhaInvalida("A planilha não tem as colunas esperadas, separadas por ponto e vírgula")
    linhas, vistos = [], set()
    for bruta in leitor:
        linha, onde = {coluna: (bruta[coluna] or "").strip() for coluna in COLUNAS}, f"linha {leitor.line_num}"
        if not any(linha.values()):
            continue
        if not linha["item"] or linha["item"] in vistos:
            raise PlanilhaInvalida(f"Item vazio ou repetido na {onde}")
        vistos.add(linha["item"])
        linha["classe_conferida"] = linha["classe_conferida"].lower()
        for coluna, outros in (("classe_sugerida", ("",)), ("classe_conferida", ("", NENHUMA, SEM_COMO_SABER))):
            if linha[coluna] not in outros and not (_CLASSE.fullmatch(linha[coluna]) and int(linha[coluna]) in classes):
                raise PlanilhaInvalida(f"{coluna} da {onde} não é uma classe do catálogo")
            if linha[coluna] not in outros:
                linha[coluna] = str(int(linha[coluna]))  # 07510 é a classe 7510
        if linha["classe_sugerida"] and linha["metodo"] not in (c.CONSULTA, c.SEMELHANCA) or not _VERSAO.fullmatch(linha["versao_modelo"]):
            raise PlanilhaInvalida(f"A {onde} não tem o método ou a versão que o modelo gravou")
        linhas.append(linha)
    return linhas


def avaliar_planilha(linhas: list[dict[str, str]]) -> dict:
    """Precisão e cobertura da sugestão nas linhas conferidas. Onde nenhuma classe serve, qualquer sugestão é erro."""
    conferidas = [linha for linha in linhas if linha["classe_conferida"] not in ("", SEM_COMO_SABER)]

    def conta(escolhidas: list[dict[str, str]]) -> dict:
        return _com_intervalo([(Previsao(0 if linha["classe_conferida"] == NENHUMA else int(linha["classe_conferida"]), (),
                                         linha["item"].rsplit("#", 1)[0]), int(linha["classe_sugerida"]) if linha["classe_sugerida"] else None)
                               for linha in escolhidas])
    trocas = Counter((linha["classe_conferida"], linha["classe_sugerida"]) for linha in conferidas
                     if linha["classe_sugerida"] and linha["classe_sugerida"] != linha["classe_conferida"])
    return {"linhas": len(linhas), "por_conferir": sum(1 for linha in linhas if not linha["classe_conferida"]),
            "sem_como_saber": sum(1 for linha in linhas if linha["classe_conferida"] == SEM_COMO_SABER),
            "sem_classe_que_sirva": sum(1 for linha in conferidas if linha["classe_conferida"] == NENHUMA),
            "versoes_do_modelo": sorted({linha["versao_modelo"] for linha in linhas}),
            "resultado": conta(conferidas),
            "por_metodo": {metodo: conta([linha for linha in conferidas if linha["classe_sugerida"] and linha["metodo"] == metodo])
                           for metodo in (c.CONSULTA, c.SEMELHANCA)},
            "trocas": [{"conferida": certa, "sugerida": errada, "itens": quantas} for (certa, errada), quantas in sorted(
                trocas.items(), key=lambda par: (-par[1], par[0]))]}


# ---------- entradas ----------

def ler_catalogo(m: Medicao) -> tuple[list[dict], dict[int, str]]:
    """PDMs com classe e o nome de cada classe."""
    pdms = [pdm for pdm in baixar_pdms(m) if pdm["codigoClasse"]]
    return pdms, {pdm["codigoClasse"]: " ".join(pdm["nomeClasse"].split()) for pdm in pdms}


def planilha(saida: Path) -> None:
    conferir_destino(saida)  # antes de qualquer leitura
    m = m16.medicao_sem_rede()
    linhas = linhas_da_planilha(itens_de_outros_sistemas(m, {})[0], c.carregar(MODELO), ler_catalogo(m)[1])
    gravar_planilha(saida, linhas)
    print(f"{len(linhas)} itens para conferir em {saida}")


def avaliar(arquivo: Path) -> None:
    _, nomes = ler_catalogo(m16.medicao_sem_rede())
    print(json.dumps(avaliar_planilha(ler_planilha(arquivo, set(nomes))), ensure_ascii=False, indent=1))


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m investigacao.m19_classificacao", description=__doc__.splitlines()[0])
    passos = leitor.add_subparsers(dest="passo")
    passos.add_parser("medir", help="a medição inteira (padrão)")
    passos.add_parser("planilha", help="grava o CSV para a conferência à mão").add_argument("--saida", type=Path, default=PLANILHA)
    passos.add_parser("avaliar", help="lê o CSV conferido e mostra precisão e cobertura").add_argument("arquivo", type=Path)
    opcoes = leitor.parse_args(argumentos)
    try:
        if opcoes.passo == "planilha":
            planilha(opcoes.saida)
        elif opcoes.passo == "avaliar":
            avaliar(opcoes.arquivo)
        else:
            medir()
    except (PlanilhaInvalida, c.ModeloInvalido) as erro:
        print(erro, file=sys.stderr)
        return 1
    return 0


def medir() -> None:
    m = m16.medicao_sem_rede()
    itens, sem_codigo, fora = ler_itens(m)
    pdms, nomes_das_classes = ler_catalogo(m)
    catalogo = [(pdm["nomePdm"], pdm["codigoClasse"]) for pdm in pdms if pdm["statusPdm"]]
    for item in itens:
        item["formas"] = formas_do_item(item)
    itens = juntar_compras(itens)
    partes = dividir(itens)
    conferir_divisao(partes)
    treino, validacao, teste = partes.values()
    onde = defaultdict(set)
    for nome, lista in partes.items():
        for item in lista:
            onde[item["controle"]].add(nome)

    candidatos, escolhidos = escolher(treino, validacao, catalogo)
    if {escolhido["fontes"] for escolhido in escolhidos.values()} != {"itens do treino e catálogo"}:
        raise RuntimeError("A escolha deixou de usar o treino e o catálogo: rever o que segue")
    parametros = {regra: parametros_de(escolhido, regra) for regra, escolhido in escolhidos.items()}
    modelos = {regra: c.treinar(exemplos_de(treino), catalogo, parametros[regra]) for regra in escolhidos}
    modelos[SO_CONSULTA] = modelo = modelos[COMBINADA]
    limites = modelo.parametros.confianca_minima, modelo.parametros.margem_minima

    # Daqui para baixo nada mais é escolhido.
    previsoes = prever_formas(modelo, teste)
    for forma, lista in previsoes.items():
        if [classe for _, classe in _decisoes(lista, *limites)] != [modelo.classificar(item["formas"][forma]).classe for item in teste]:
            raise RuntimeError("A regra medida não é a que o classificador aplica")
    principal = previsoes[FORMA_PRINCIPAL]
    textos = {palavras for palavras, _ in modelo.documentos}
    classes = por_classe(principal, *limites, nomes_das_classes)
    usadas = {item["controle"] for item in treino + validacao}
    achados = itens_achados_na_pesquisa(m, sem_codigo)
    na_pesquisa = [item for item in achados if item["controle"] not in usadas]  # compra do treino não confere nada
    classe_do_codigo = {item["codigo"]: item["classe"] for item in itens}
    classe_do_codigo.update({registro["codigoItemCatalogo"]: registro["codigoClasse"] for registro in m16.ler_registros(m)["registros"].values()})
    outros_sem_codigo, outros_com_classe, outros_com_codigo = itens_de_outros_sistemas(m, classe_do_codigo)

    def externa(lista: list[dict]) -> dict:
        return {"classes": len({item["classe"] for item in lista}), **comparar(modelos, lista, lambda item: item["curta"])}

    materiais = [item for item in sem_codigo if item["material"]]
    gravar("m19_classificacao", __doc__.splitlines()[0], m, {
        "tipo": "avaliação em amostra por conglomerado (a da medição 3); ver no cabeçalho do script o que a base não mede",
        "metodo": c.METODO,
        "base": {
            "itens_com_classe_de_material": len(itens), "compras": len({item["compra"] for item in itens}),
            "classes": len({item["classe"] for item in itens}), "pdms": len({item["pdm"] for item in itens}),
            "fora_da_base": fora,
            "nome_do_pdm_abre_o_texto_curto": proporcao(sum(c.normalizar(item["curta"])[:len(c.normalizar(item["nome_do_pdm"]))]
                                                           == c.normalizar(item["nome_do_pdm"]) for item in itens), len(itens)),
            "catalogo": {"pdms": len(pdms), "pdms_ativos": len(catalogo), "classes_dos_ativos": len({classe for _, classe in catalogo}),
                         "nomes_ativos_em_mais_de_uma_classe": sum(1 for varias in modelo.classes_do_nome.values() if len(varias) > 1)}},
        "alvo": {"escolhido": "classe de material", "suporte_por_classe": suporte(partes, "classe"), "suporte_por_pdm": suporte(partes, "pdm")},
        "divisao": {
            "chave": "compra, juntando as que têm o mesmo número de controle no PNCP", "parcelas": PARCELAS,
            "partes": {nome: {"itens": len(lista), "compras": len({item["compra"] for item in lista})} for nome, lista in partes.items()},
            "compras_em_mais_de_uma_parte": sum(1 for partes_da_compra in onde.values() if len(partes_da_compra) > 1),
            "classes_do_teste_sem_item_no_treino": len({item["classe"] for item in teste} - {item["classe"] for item in treino})},
        "escolha_na_validacao": {
            "precisao_minima_em_cada_forma": PRECISAO_MINIMA, "combinacoes": candidatos,
            "escolhida": {regra: {"fontes": escolhidos[regra]["fontes"], **vars(parametros[regra])} for regra in escolhidos},
            "combinada_com_os_limites_da_semelhanca_sozinha": {
                forma: desempenho(lista, parametros[SO_SEMELHANCA].confianca_minima, parametros[SO_SEMELHANCA].margem_minima)
                for forma, lista in prever_formas(modelos[SO_SEMELHANCA], validacao).items()},
            "consulta": consulta_exata_e_solta(modelo, validacao)},
        "modelo": {"versao": modelo.versao, "documentos": len(modelo.documentos), "nomes_do_catalogo": len(modelo.classes_do_nome),
                   "rotulos": len(modelo.rotulos), "palavras": len({palavra for palavras, _ in modelo.documentos for palavra in palavras})},
        "teste": {
            "por_forma": {forma: comparar(modelos, teste, lambda item: item["formas"][forma]) for forma in FORMAS},
            "consulta": consulta_exata_e_solta(modelo, teste),
            "por_novidade": {forma: por_novidade(teste, previsoes[forma], treino, textos, limites) for forma in FORMAS[1:]},
            "curva": {forma: curva(lista) for forma, lista in previsoes.items()},
            "classes_por_suporte": classes_por_suporte(classes),
            "por_classe": {"forma_do_texto": FORMA_PRINCIPAL, "classes": classes},
            "confusoes": {forma: confusoes(previsoes[forma], *limites, nomes_das_classes) for forma in FORMAS}},
        "fora_do_teste": {
            "sem_codigo_no_modulo_e_com_classe_na_pesquisa_de_precos": {
                "excluidos_por_ser_de_compra_do_treino_ou_da_validacao": len(achados) - len(na_pesquisa), **externa(na_pesquisa)},
            "outros_sistemas_do_pncp_com_codigo_do_catalogo": {"itens_com_codigo": outros_com_codigo, **externa(outros_com_classe)},
            "servico_com_classe_de_material_atribuida": alcance(modelos, [item for item in sem_codigo if not item["material"]])},
        "alcance_em_itens_sem_codigo": {
            "compras_gov_antes_do_corte": alcance(modelos, [item for item in materiais if not item["depois_do_corte"]]),
            "compras_gov_depois_do_corte": alcance(modelos, [item for item in materiais if item["depois_do_corte"]]),
            "outros_sistemas_do_pncp": alcance(modelos, outros_sem_codigo)},
        "maquina": medir_desempenho_da_maquina(treino, catalogo, modelo.parametros, materiais),
    })


if __name__ == "__main__":
    sys.exit(main())
