"""Indicador de qualidade dos dados publicados: o que a fonte preenche e o que dá para usar.

Mede a publicação, nunca a conduta de quem comprou. São contagens de registros, sem nota, sem peso e sem ordem de
melhor para pior. Tudo sai das linhas já tratadas e mascaradas, as mesmas da coleta e das classes mantidas de uma
versão anterior, e nenhum campo de fornecedor é lido.

- `criterio`: quantos registros têm o critério de julgamento confirmado como preço unitário, quantos são por maior
  desconto e quantos a fonte não confirma. Maior desconto é uma forma de compra, não uma falha: o que ele diz é que o
  preço não se compara. `nas_estatisticas` são os de preço unitário com preço acima de zero;
- `unidade`: cada registro está em um de três grupos. Sem unidade; com a marca `unidade_a_conferir`; ou utilizável, que
  é o resto. A marca só é calculada em grupo com preços suficientes (`precos.py`), e `utilizavel_nao_avaliada` diz
  quantos dos utilizáveis ficaram fora da regra;
- `campos`: registros com data, UF, município, unidade, capacidade e marca preenchidos.
  - capacidade: a fonte sempre traz um número, e zero é o normal quando a unidade é a própria medida, como o quilo. Só
    conta onde ela faz falta, na embalagem que vem com uma medida ("EMB KG"), e aí zero é falta (`de` é quantos são);
  - marca: a que o site omitiu para não identificar o fornecedor conta como preenchida, porque a fonte a publicou
    (`omitidas` diz quantas). Só pontuação, como um traço, conta como vazia. Um texto como "não se aplica" conta como
    preenchido: a regra não interpreta o que está escrito;
- `idade`: dias entre a data da compra e o fim da coleta da classe, no horário de Brasília, que é o da data da compra.

A idade não é atraso de publicação. A pesquisa de preços não informa quando cada registro foi publicado, só a data da
compra, e o acervo não guarda os horários de atualização da fonte. O que dá para observar é a compra mais recente que já
estava lá no dia da coleta. As outras idades dependem mais de quanto tempo de histórico a fonte mantém.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta, timezone

from investigacao import estatistica
from investigacao.m05_precos import MAIOR_DESCONTO, NAO_CONFIRMADO, PRECO_UNITARIO, unidade_de
from investigacao.m09_prova_de_conceito import ESFERAS
from observatorio import precos

O_QUE_MEDE = ("Este indicador mede a qualidade dos dados publicados na fonte (preenchimento e usabilidade das unidades e critérios), "
              "nunca a conduta do órgão comprador.")
MINIMO_DE_REGISTROS = 20  # com menos que isto, a unidade compradora não entra e a idade não tem quartis
SEM_UNIDADE = unidade_de({})
_BRASILIA = timezone(timedelta(hours=-3))  # fixo: não há horário de verão desde 2019
CAMPOS = ("data", "uf", "municipio", "unidade", "capacidade", "marca")


def _parte(quantos: int, total: int) -> dict:
    return {"registros": quantos, "parcela": round(quantos / total, 4) if total else None}


def _contar(linhas: list[dict], condicao: Callable[[dict], bool]) -> int:
    return sum(1 for linha in linhas if condicao(linha))


def sem_unidade(linha: dict) -> bool:
    return linha["unidade"] == SEM_UNIDADE


def sem_capacidade(linha: dict) -> bool:
    """A embalagem vem com uma medida, mas a fonte não diz quanto cabe nela ("EMB KG")."""
    return _embalagem_com_medida(linha) and not linha["capacidade"]


def _embalagem_com_medida(linha: dict) -> bool:
    """A unidade tem sigla e medida, como "EMB 5 KG" ou, sem a capacidade, "EMB KG". Vale porque as siglas da fonte não
    têm espaço: a unidade tratada junta as partes com um."""
    return " " in linha["unidade"] and not sem_unidade(linha)


def _marca_preenchida(linha: dict) -> bool:
    return linha["marca_omitida"] or any(letra.isalnum() for letra in linha["marca"] or "")


def _criterio(linhas: list[dict]) -> dict:
    por_nome = {"preco_unitario": PRECO_UNITARIO, "maior_desconto": MAIOR_DESCONTO, "nao_confirmado": NAO_CONFIRMADO}
    return {**{nome: _parte(_contar(linhas, lambda linha: linha["criterio"] == criterio), len(linhas))
               for nome, criterio in por_nome.items()},
            "nas_estatisticas": _parte(_contar(linhas, precos.comparavel), len(linhas))}


def _unidade(linhas: list[dict]) -> dict:
    com_unidade = [linha for linha in linhas if not sem_unidade(linha)]
    utilizaveis = [linha for linha in com_unidade if linha["unidade_a_conferir"] is not True]
    return {nome: _parte(quantos, len(linhas)) for nome, quantos in (
        ("utilizavel", len(utilizaveis)), ("a_conferir", len(com_unidade) - len(utilizaveis)),
        ("sem_unidade", len(linhas) - len(com_unidade)),
        ("utilizavel_nao_avaliada", _contar(utilizaveis, lambda linha: linha["unidade_a_conferir"] is None)))}


def _campos(linhas: list[dict]) -> dict:
    com_medida = [linha for linha in linhas if _embalagem_com_medida(linha)]
    return {
        **{campo: _parte(_contar(linhas, lambda linha: linha[campo] is not None), len(linhas)) for campo in ("data", "uf", "municipio")},
        "unidade": _parte(_contar(linhas, lambda linha: not sem_unidade(linha)), len(linhas)),
        "capacidade": {**_parte(_contar(com_medida, lambda linha: not sem_capacidade(linha)), len(com_medida)), "de": len(com_medida)},
        "marca": {**_parte(_contar(linhas, _marca_preenchida), len(linhas)), "omitidas": _contar(linhas, lambda linha: linha["marca_omitida"])}}


def _idade(linhas: list[dict], dia_da_coleta: dict[int, date]) -> dict:
    """Em dias. Data de compra depois da coleta não tem idade: só é contada."""
    dias = [(dia_da_coleta[linha["classe"]] - date.fromisoformat(linha["data"])).days for linha in linhas if linha["data"]]
    idades = sorted(dia for dia in dias if dia >= 0)
    quartis = {nome: round(estatistica.quantil(idades, ponto), 1) if len(idades) >= MINIMO_DE_REGISTROS else None
               for nome, ponto in (("q1", 0.25), ("mediana", 0.5), ("q3", 0.75))}
    return {"registros": len(idades), "compras_depois_da_coleta": len(dias) - len(idades),
            "da_mais_recente": idades[0] if idades else None, **quartis, "da_mais_antiga": idades[-1] if idades else None}


def medir(linhas: list[dict], dia_da_coleta: dict[int, date]) -> dict:
    """As medidas de um conjunto de linhas."""
    return {"registros": len(linhas), "criterio": _criterio(linhas), "unidade": _unidade(linhas), "campos": _campos(linhas),
            "idade": _idade(linhas, dia_da_coleta)}


def agrupar(linhas: Iterable[dict], coluna: str) -> dict:
    grupos = defaultdict(list)
    for linha in linhas:
        grupos[linha[coluna]].append(linha)
    return grupos


def mais_recente(linhas: list[dict], coluna: str) -> str | None:
    """A fonte às vezes muda um nome: vale o da compra mais recente que o traz."""
    preenchidas = [linha for linha in linhas if linha[coluna]]
    return max(preenchidas, key=lambda linha: (linha["data"] or "", linha["registro"]))[coluna] if preenchidas else None


def dias_da_coleta(coleta_de: dict[int, str]) -> dict[int, date]:
    """O dia, em Brasília, em que terminou a coleta de cada classe. `coleta_de` traz o horário em UTC."""
    return {classe: datetime.fromisoformat(fim).astimezone(_BRASILIA).date() for classe, fim in coleta_de.items()}


def compradoras(linhas: list[dict]) -> dict[str, list[dict]]:
    """As unidades compradoras com registros suficientes, na ordem do código."""
    return {uasg: grupo for uasg, grupo in sorted((par for par in agrupar(linhas, "uasg").items() if par[0] is not None))
            if len(grupo) >= MINIMO_DE_REGISTROS}


def calcular(linhas: list[dict], coleta_de: dict[int, str]) -> dict:
    """O indicador inteiro: geral, por esfera, por UF, por classe e por unidade compradora com registros suficientes.

    `coleta_de` é o fim da coleta de cada classe, em UTC. A ordem das listas é a do código ou da sigla, com o que não foi informado no
    fim. Nenhuma é ordenada por resultado.
    """
    dias = dias_da_coleta(coleta_de)
    por_esfera, por_uf = (agrupar(linhas, coluna) for coluna in ("esfera", "uf"))
    ordem_das_esferas = [*ESFERAS, *sorted(set(por_esfera) - set(ESFERAS) - {None}), None]
    return {
        "o_que_mede": O_QUE_MEDE, "minimo_de_registros": MINIMO_DE_REGISTROS, "geral": medir(linhas, dias),
        "por_esfera": [{"esfera": esfera, "nome": ESFERAS.get(esfera), **medir(por_esfera[esfera], dias)}
                       for esfera in ordem_das_esferas if esfera in por_esfera],
        "por_uf": [{"uf": uf, **medir(por_uf[uf], dias)} for uf in sorted(por_uf, key=lambda uf: (uf is None, uf or ""))],
        "por_classe": [{"classe": classe, "nome": mais_recente(grupo, "nome_da_classe"), **medir(grupo, dias)}
                       for classe, grupo in sorted(agrupar(linhas, "classe").items())],
        "unidades_compradoras": len({linha["uasg"] for linha in linhas} - {None}),
        "por_unidade_compradora": [{"uasg": uasg, "nome": mais_recente(grupo, "nome_da_unidade_compradora"), **medir(grupo, dias)}
                                   for uasg, grupo in compradoras(linhas).items()]}
