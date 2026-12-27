"""Páginas das unidades compradoras e a comparação dos preços delas com os de órgãos parecidos.

Tudo sai das linhas já tratadas e mascaradas, as da coleta e as das classes mantidas de uma versão anterior. A unidade
compradora é a UASG, a repartição que fez a compra; um órgão pode ter várias. Só tem página quem tem
`qualidade.MINIMO_DE_REGISTROS` registros ou mais e código de seis algarismos, que é o que a fonte usa: o código vira nome
de arquivo, e qualquer outra coisa não chega a formar um caminho.

Comparação. Para cada código de catálogo e unidade de fornecimento, a mediana dos preços do órgão fica ao lado da mediana e
dos quartis dos preços de órgãos parecidos:

- parecidas são as outras unidades compradoras da mesma esfera e da mesma UF. Se não houver MINIMO_DE_PARES delas com
  MINIMO_DE_PRECOS_DOS_PARES preços ao todo, valem as da mesma esfera no Brasil. Se nem assim houver, não há comparação. O
  grupo usado vai junto de cada resultado;
- a própria unidade nunca entra nos pares. Quem não informa a esfera não tem pares, e quem não informa a UF só tem os do
  Brasil;
- os quartis são dos preços, não dos órgãos: um par com mais compras pesa mais;
- só entra o preço que as estatísticas usam (`precos.comparavel`, que já recusa a embalagem ambígua) e cuja unidade não deixa
  dúvida: informada e sem a marca `unidade_a_conferir`. É mais rígido que a página do material, em que o preço com a marca
  continua nas contas. Lá o grupo com a marca tem pelo menos 20 preços, e um deles quase não muda a
  mediana. Aqui o órgão muitas vezes tem um preço só, e a unidade errada viraria uma razão de dezenas de vezes;
- o valor atípico continua na conta, como na página do material, e a quantidade vai anotada;
- com a série do IPCA (`ipca.py`), os dois lados usam o preço corrigido, porque órgãos parecidos compram em anos diferentes. A
  compra sem correção, de mês posterior ao último IPCA ou sem data, fica fora e é contada: o valor da época dela não se compara
  com os corrigidos. `valores` diz, no índice e em cada órgão, se a comparação é corrigida e para que mês, e
  `mediana_da_epoca` guarda a mediana do órgão nos preços que estão no registro.

`razao` é a mediana do órgão dividida pela dos pares, só onde há pares. Dois casos levam um `aviso`, porque ali a unidade
costuma ser outra, como a caixa lançada como peça sem que nenhuma marca a alcance:

- o terceiro quartil dos pares passa de FAIXA_MAXIMA vezes o primeiro: eles já não informam a mesma coisa, a mediana cai entre
  dois preços diferentes, e a razão não é calculada;
- a razão é de DIFERENCA_A_CONFERIR vezes ou mais, para cima ou para baixo: ela aparece, com o aviso para conferir a unidade.

As duas medianas ficam à vista nos dois casos. Não há nota, faixa de bom ou ruim nem ordem por preço: as listas seguem o
alfabeto.

Fornecedores. Quem tem nome é contado pelo CNPJ. Quem está sem nome sai só pelo número de registros de cada classe: na
classe mantida de uma versão anterior não há como saber quantos fornecedores diferentes são, e um número que valesse só para
a coleta nova mudaria de sentido entre uma publicação e outra.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable

from investigacao import estatistica
from investigacao import privacidade as p
from investigacao.texto import sem_acentos
from observatorio import precos, qualidade
from observatorio.fornecedores import COM_NOME_NA_LISTA
from observatorio.ipca import Serie
from observatorio.qualidade import MINIMO_DE_REGISTROS

O_QUE_COMPARA = ("A comparação com órgãos parecidos serve para dar contexto e nunca avalia a conduta de quem comprou. O preço de um mesmo "
                 "código muda com o tamanho do lote, a entrega e a distância, o prazo, a data da compra, a marca e a especificação.")
MINIMO_DE_PARES = 5
MINIMO_DE_PRECOS_DOS_PARES = 10
MESMA_UF, NO_BRASIL, SEM_PARES = "mesma esfera e UF", "mesma esfera no Brasil", "sem pares suficientes"
FAIXA_MAXIMA = 5  # terceiro quartil dos pares dividido pelo primeiro; decisão, olhando as comparações reais
DIFERENCA_A_CONFERIR = precos.VEZES_DO_LOTE  # o mesmo limite que marca o lote lançado como unidade
FAIXA_LARGA, CONFERIR = "faixa dos pares larga demais", "confira a unidade"

_UASG = re.compile(r"[0-9]{6}")


def codigo_valido(uasg) -> bool:
    """O código pode virar nome de arquivo. Com fullmatch, nem uma quebra de linha no fim passa."""
    return isinstance(uasg, str) and _UASG.fullmatch(uasg) is not None


def comparavel(linha: dict) -> bool:
    """O preço entra na comparação entre órgãos: está nas estatísticas, e a unidade dele não deixa dúvida."""
    return precos.comparavel(linha) and linha["unidade_a_conferir"] is not True and not qualidade.sem_unidade(linha)


def _valor(linha: dict, serie: Serie | None) -> float | None:
    """O preço que entra na comparação: o corrigido, se há série, ou o da época."""
    return serie.corrigir(linha["preco"], linha["data"]) if serie else linha["preco"]


def _periodo(datas) -> list[str] | None:
    datas = [quando for quando in datas if quando]
    return [min(datas), max(datas)] if datas else None


# ---------- pares ----------

def _ofertas(linhas: list[dict], lugar_de: dict[str, tuple], serie: Serie | None = None) -> dict[tuple, list[tuple]]:
    """Os preços comparáveis em ordem, como (preço, UASG, data). A chave é (código, unidade, esfera) para o Brasil e a mesma
    com a UF para cada estado: quem tem pares na UF não percorre os do país inteiro."""
    ofertas = defaultdict(list)
    for linha in linhas:
        if linha["uasg"] is not None and comparavel(linha) and (valor := _valor(linha, serie)) is not None:
            esfera, uf = lugar_de[linha["uasg"]]
            no_brasil = (linha["codigo"], linha["unidade"], esfera)
            for chave in (no_brasil, (*no_brasil, uf)):
                ofertas[chave].append((valor, linha["uasg"], linha["data"]))
    for lista in ofertas.values():
        lista.sort(key=lambda oferta: oferta[0])
    return ofertas


def _pares(ofertas: dict[tuple, list[tuple]], no_brasil: tuple, uasg: str, uf: str | None) -> dict:
    """O grupo de pares usado e a distribuição dos preços dele, sem arredondar. Sem esfera, não há pares; sem UF, só os do Brasil."""
    esfera, valores, orgaos = no_brasil[-1], [], 0
    for grupo, chave in ((MESMA_UF, (*no_brasil, uf) if uf else None), (NO_BRASIL, no_brasil)):
        escolhidas = [oferta for oferta in ofertas.get(chave, ()) if oferta[1] != uasg] if esfera else []
        valores, orgaos = [oferta[0] for oferta in escolhidas], len({oferta[1] for oferta in escolhidas})
        if orgaos >= MINIMO_DE_PARES and len(valores) >= MINIMO_DE_PRECOS_DOS_PARES:
            q1, mediana, q3 = (estatistica.quantil(valores, ponto) for ponto in (0.25, 0.5, 0.75))
            return {"grupo": grupo, "orgaos": orgaos, "precos": len(valores), "mediana": mediana, "q1": q1, "q3": q3,
                    "periodo": _periodo(oferta[2] for oferta in escolhidas)}
    return {"grupo": SEM_PARES, "orgaos": orgaos, "precos": len(valores), "mediana": None, "q1": None, "q3": None, "periodo": None}


def _razao(mediana: float, pares: dict) -> tuple[float | None, str | None]:
    """A razão entre as medianas e o aviso que vai junto dela, ou no lugar dela."""
    if pares["mediana"] is None:
        return None, None
    if pares["q3"] > FAIXA_MAXIMA * pares["q1"]:
        return None, FAIXA_LARGA
    razao = round(mediana / pares["mediana"], 4)  # o aviso vale para o número que sai: 1,40 por 0,14 não dá 10 em binário
    return razao, CONFERIR if razao >= DIFERENCA_A_CONFERIR or razao <= 1 / DIFERENCA_A_CONFERIR else None


def _mediana(valores: Iterable[float]) -> float:
    return estatistica.quantil(sorted(valores), 0.5)


def _comparacao(linhas: list[dict], ofertas: dict[tuple, list[tuple]], uasg: str, esfera: str | None, uf: str | None,
                serie: Serie | None) -> dict:
    """Um código numa unidade de fornecimento: os preços do órgão e os dos pares."""
    primeira, sem_duvida = linhas[0], [linha for linha in linhas if comparavel(linha)]
    usadas = [linha for linha in sem_duvida if _valor(linha, serie) is not None]
    # A embalagem ambígua tem preço unitário: o que está em dúvida é a unidade.
    sem_preco = sum(1 for linha in linhas if precos.motivo_de_fora(linha) not in (None, precos.SEM_CAPACIDADE, precos.SEM_MEDIDA))
    mediana = _mediana(_valor(linha, serie) for linha in usadas) if usadas else None
    pares = _pares(ofertas, (primeira["codigo"], primeira["unidade"], esfera), uasg, uf) if usadas else None
    razao, aviso = _razao(mediana, pares) if pares else (None, None)
    if pares and pares["mediana"] is not None:
        pares.update({ponto: round(pares[ponto], 6) for ponto in ("mediana", "q1", "q3")})
    return {
        "pdm": primeira["pdm"], "material": primeira["nome_do_pdm"], "codigo": primeira["codigo"], "unidade": primeira["unidade"],
        "registros": len(linhas), "precos": len(usadas), "mediana": round(mediana, 6) if usadas else None,
        **({"mediana_da_epoca": round(_mediana(linha["preco"] for linha in usadas), 6) if usadas else None} if serie else {}),
        "periodo": _periodo(linha["data"] for linha in usadas),
        "valores_atipicos": sum(1 for linha in usadas if linha["valor_atipico"]),
        "fora_da_comparacao": {"sem_preco_unitario": sem_preco, "unidade_em_duvida": len(linhas) - sem_preco - len(sem_duvida),
                               **({"sem_correcao": len(sem_duvida) - len(usadas)} if serie else {})},
        "pares": pares, "razao": razao, "aviso": aviso}


# ---------- fornecedores ----------

def _fornecedores(linhas: list[dict]) -> dict:
    """Quem tem nome, pelo CNPJ; quem não tem, só os registros de cada classe. As contagens somam todos os registros."""
    por_documento = qualidade.agrupar((linha for linha in linhas if linha["fornecedor_documento"]), "fornecedor_documento")
    em_ordem = sorted(por_documento, key=lambda documento: (-len(por_documento[documento]), documento))
    demais = em_ordem[COM_NOME_NA_LISTA:]
    sem_nome = Counter(linha["fornecedor_classe"] for linha in linhas if not linha["fornecedor_documento"])
    return {
        "com_nome": [{"documento": documento, "nome": qualidade.mais_recente(por_documento[documento], "fornecedor_nome"),
                      "registros": len(por_documento[documento])} for documento in em_ordem[:COM_NOME_NA_LISTA]],
        "demais_com_nome": {"fornecedores": len(demais), "registros": sum(len(por_documento[documento]) for documento in demais)}
        if demais else None,
        "sem_nome": [{"classe": classe, "registros": sem_nome[classe]} for classe in p.MASCARADOS if classe in sem_nome]}


# ---------- índice e páginas ----------

def ordem_alfabetica(nome: str | None, codigo: str) -> tuple:
    """Sem acento nem caixa. Quem não tem nome vai para o fim, e o código desempata."""
    return nome is None, sem_acentos(nome or "").lower(), codigo


def _ordem_da_comparacao(comparacao: dict) -> tuple:
    return (*ordem_alfabetica(comparacao["material"], comparacao["pdm"]), comparacao["codigo"], comparacao["unidade"])


def calcular(linhas: list[dict], coleta_de: dict[int, str], serie: Serie | None = None) -> tuple[dict, dict[str, dict]]:
    """O índice e o resumo de cada unidade compradora que tem página. `coleta_de` é como em `qualidade.calcular`."""
    dias = qualidade.dias_da_coleta(coleta_de)
    valores = {"corrigidos_pelo_ipca": serie is not None, "referencia": serie.referencia if serie else None}
    por_uasg = {uasg: grupo for uasg, grupo in qualidade.agrupar(linhas, "uasg").items() if uasg is not None}
    lugar_de = {uasg: (qualidade.mais_recente(grupo, "esfera"), qualidade.mais_recente(grupo, "uf")) for uasg, grupo in por_uasg.items()}
    suficientes = qualidade.compradoras(linhas)
    com_pagina = {uasg: grupo for uasg, grupo in suficientes.items() if codigo_valido(uasg)}
    ofertas = _ofertas(linhas, lugar_de, serie)
    resumos = {}
    for uasg, grupo in com_pagina.items():
        esfera, uf = lugar_de[uasg]
        comparacoes = sorted((_comparacao(do_grupo, ofertas, uasg, esfera, uf, serie) for do_grupo in precos.por_grupo(grupo).values()),
                             key=_ordem_da_comparacao)
        resumos[uasg] = {
            "uasg": uasg, "nome": qualidade.mais_recente(grupo, "nome_da_unidade_compradora"), "esfera": esfera, "uf": uf,
            "municipio": qualidade.mais_recente(grupo, "nome_do_municipio"), "registros": len(grupo),
            "compras": len({linha["compra"] for linha in grupo}), "materiais": len({linha["pdm"] for linha in grupo}),
            "valores": valores, "comparacoes": comparacoes, "fornecedores": _fornecedores(grupo), "qualidade": qualidade.medir(grupo, dias)}
    feitas = [comparacao for resumo in resumos.values() for comparacao in resumo["comparacoes"] if comparacao["pares"]]
    grupos_usados, avisos = Counter(feita["pares"]["grupo"] for feita in feitas), Counter(feita["aviso"] for feita in feitas)
    indice = {
        "o_que_compara": O_QUE_COMPARA, "valores": valores, "minimo_de_registros": MINIMO_DE_REGISTROS, "minimo_de_pares": MINIMO_DE_PARES,
        "minimo_de_precos_dos_pares": MINIMO_DE_PRECOS_DOS_PARES, "unidades_compradoras": len(por_uasg),
        "com_registros_e_codigo_fora_do_formato": len(suficientes) - len(com_pagina),
        "comparacoes": {grupo: grupos_usados[grupo] for grupo in (MESMA_UF, NO_BRASIL, SEM_PARES)},
        "avisos": {aviso: avisos[aviso] for aviso in (FAIXA_LARGA, CONFERIR)},
        "orgaos": [{campo: resumo[campo] for campo in ("uasg", "nome", "esfera", "uf", "municipio", "registros", "compras", "materiais")}
                   for resumo in sorted(resumos.values(), key=lambda resumo: ordem_alfabetica(resumo["nome"], resumo["uasg"]))]}
    return indice, resumos
