"""Páginas dos fornecedores que aparecem com nome: o que cada um forneceu, para quem e por quanto.

Quem entra. Só a linha que `fornecedores.aplicar` deixou como pessoa jurídica, com o CNPJ e a razão social que ela já traz. Pessoa
física, empresário individual, empresa de uma pessoa só, estrangeiro, identificador não reconhecido e quem ficou sem confirmação não
têm página, entrada no índice nem arquivo, mesmo que a linha traga um documento por engano. Quem pediu a retirada já chega aqui sem nome.
Sem o cadastro do CNPJ ninguém é confirmado, e a lista sai vazia.

O CNPJ completo é a chave e vira nome de arquivo, então cada filial tem a sua página. Um documento fora do formato, com o dígito
verificador errado ou sem razão social numa linha de pessoa jurídica para a geração: seria um erro de quem trata as linhas.

O índice diz também quem não está na lista: quantos registros há em cada classe sem nome e, quando dá para saber, quantos
fornecedores. Numa classe mantida de uma versão anterior, quem está sem nome não tem identificador, e o número sai como desconhecido.

Preços. Para cada código de catálogo e unidade de fornecimento, a mediana dos preços do fornecedor fica ao lado da mediana de todos
os preços do grupo, que é a mesma da página do material e inclui os dele. As duas são da época. Com a série do IPCA, a corrigida
vai junto, sem trocar nenhuma. Quando a mediana de todos junta preços distantes (`precos.dispersao`), ela leva o `aviso`. Só entra o
preço que as estatísticas usam (`precos.comparavel`). Na embalagem
ambígua não há mediana nenhuma. Sem unidade informada, não há como dizer que ela é a mesma, e a mediana de todos não aparece.

Não há razão entre as medianas, soma de valores nem ordem por preço ou por tamanho: as listas seguem o alfabeto. O preço vezes a
quantidade não é somado porque um engano de unidade num registro só mudaria o total de um fornecedor inteiro.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection

from investigacao import estatistica
from investigacao import privacidade as p
from investigacao.documento import cnpj_valido
from investigacao.m09_prova_de_conceito import ESFERAS
from observatorio import precos, qualidade
from observatorio.ipca import Serie
from observatorio.orgaos import _periodo, ordem_alfabetica

O_QUE_MOSTRA = ("O número de registros depende do que já foi coletado. Ele não mede o tamanho do fornecedor, quanto ele vendeu nem a "
                "qualidade do que entregou. O preço de um mesmo código muda com o tamanho do lote, a entrega e a distância, o prazo, a data "
                "da compra, a marca e a especificação.")
QUEM_ENTRA = ("Só tem página a pessoa jurídica confirmada no cadastro do CNPJ da Receita Federal. Pessoa física, empresário individual, MEI e "
              "empresa de uma pessoa só não aparecem com nome em nenhuma parte do site. Por isso esta lista não é a de todos os fornecedores.")

_CNPJ = re.compile(r"[0-9A-Z]{12}[0-9]{2}")


class PerfilInvalido(ValueError):
    """Linha de pessoa jurídica sem CNPJ ou sem nome que possa sair. A mensagem não diz de quem é."""


def codigo_valido(documento) -> bool:
    """O CNPJ pode virar nome de arquivo: 14 posições, sem pontuação, com o dígito verificador certo."""
    return isinstance(documento, str) and _CNPJ.fullmatch(documento) is not None and cnpj_valido(documento)


def cnpj_formatado(documento: str) -> str:
    return f"{documento[:2]}.{documento[2:5]}.{documento[5:8]}/{documento[8:12]}-{documento[12:]}"


def com_nome(linhas: list[dict]) -> dict[str, list[dict]]:
    """As linhas de cada pessoa jurídica que aparece com nome, na ordem do CNPJ."""
    grupos = defaultdict(list)
    for linha in linhas:
        if linha["fornecedor_classe"] != p.PESSOA_JURIDICA:
            continue
        if not codigo_valido(linha["fornecedor_documento"]) or not (linha["fornecedor_nome"] or "").strip():
            raise PerfilInvalido("Há registro de pessoa jurídica sem CNPJ válido ou sem razão social")
        grupos[linha["fornecedor_documento"]].append(linha)
    return dict(sorted(grupos.items()))


# ---------- preços ----------

def _medianas(linhas: list[dict], serie: Serie | None) -> dict | None:
    """A mediana dos preços comparáveis e as datas deles, na época e, com a série, corrigida. None se não há nenhum.

    `sem_correcao` diz quantos desses preços ficam fora da mediana corrigida.
    """
    usadas = [linha for linha in linhas if precos.comparavel(linha)]
    if not usadas:
        return None
    medidas = {"precos": len(usadas),
               "mediana": precos.arredondar_preco(estatistica.quantil(sorted(linha["preco"] for linha in usadas), 0.5)),
               "periodo": _periodo(linha["data"] for linha in usadas)}
    if serie:
        corrigidos = sorted(valor for linha in usadas if (valor := serie.corrigir(linha["preco"], linha["data"])) is not None)
        medidas.update(mediana_corrigida=precos.arredondar_preco(estatistica.quantil(corrigidos, 0.5)) if corrigidos else None,
                       sem_correcao=len(usadas) - len(corrigidos))
    return medidas


def _de_todos(linhas: list[dict], serie: Serie | None) -> dict | None:
    """As medianas do grupo inteiro e, se houver, o aviso de que elas juntam preços distantes."""
    medidas = _medianas(linhas, serie)
    aviso = precos.dispersao([linha["preco"] for linha in linhas if precos.comparavel(linha)]).get("aviso")
    return {**medidas, "aviso": aviso} if aviso else medidas


def _item(linhas: list[dict], de_todos: dict | None, serie: Serie | None, nomes: dict[str, str | None]) -> dict:
    """Um código numa unidade de fornecimento: os preços do fornecedor e os de todos. `nomes` são os dos materiais."""
    primeira, dele = linhas[0], _medianas(linhas, serie)
    mesma_unidade = not qualidade.sem_unidade(primeira) and not precos.embalagem_ambigua(primeira)
    return {
        "pdm": primeira["pdm"], "material": primeira["nome_do_pdm"] or nomes[primeira["pdm"]], "codigo": primeira["codigo"],
        "unidade": primeira["unidade"],
        "registros": len(linhas), "do_fornecedor": dele,
        "de_todos": de_todos if dele and mesma_unidade else None, "unidade_informada": mesma_unidade,
        "valores_atipicos": sum(1 for linha in linhas if linha["valor_atipico"]),
        "unidades_a_conferir": sum(1 for linha in linhas if linha["unidade_a_conferir"])}


# ---------- quem comprou ----------

def _compradores(linhas: list[dict], com_pagina: Collection[str], lugar_de: dict[str, dict]) -> list[dict]:
    """As unidades compradoras, em ordem alfabética. `pagina` diz se há `orgao/<uasg>.html` para levar o link."""
    registros = Counter(linha["uasg"] for linha in linhas if linha["uasg"] is not None)
    return sorted(({"uasg": uasg, **lugar_de[uasg], "registros": quantos, "pagina": uasg in com_pagina} for uasg, quantos in registros.items()),
                  key=lambda comprador: ordem_alfabetica(comprador["nome"], comprador["uasg"]))


def _por_uf(linhas: list[dict]) -> list[dict]:
    registros = Counter(linha["uf"] for linha in linhas)
    return [{"uf": uf, "registros": registros[uf]} for uf in sorted(registros, key=lambda uf: (uf is None, uf or ""))]


def _por_esfera(linhas: list[dict]) -> list[dict]:
    """Na ordem de sempre: federal, estadual, municipal e distrital; depois, o que a fonte trouxer de novo e o não informado."""
    registros = Counter(linha["esfera"] for linha in linhas)
    ordem = [*ESFERAS, *sorted(set(registros) - set(ESFERAS) - {None}), None]
    return [{"esfera": esfera, "registros": registros[esfera]} for esfera in ordem if esfera in registros]


# ---------- índice e páginas ----------

def calcular(linhas: list[dict], com_pagina: Collection[str], sem_nome: dict[str, int] | None,
             serie: Serie | None = None) -> tuple[dict, dict[str, dict]]:
    """O índice e o resumo de cada fornecedor com nome.

    `com_pagina` são as unidades compradoras que têm página. `sem_nome` diz quantos fornecedores distintos há em cada classe sem nome,
    ou é None quando não dá para saber.
    """
    grupos = com_nome(linhas)
    de_todos = {grupo: _de_todos(do_grupo, serie) for grupo, do_grupo in precos.por_grupo(linhas).items()}
    lugar_de = {uasg: {"nome": qualidade.mais_recente(grupo, "nome_da_unidade_compradora"), "esfera": qualidade.mais_recente(grupo, "esfera"),
                       "uf": qualidade.mais_recente(grupo, "uf")}
                for uasg, grupo in qualidade.agrupar(linhas, "uasg").items() if uasg is not None}
    valores = {"corrigidos_pelo_ipca": serie is not None, "referencia": serie.referencia if serie else None}
    resumos, nomes = {}, precos.nomes_por_codigo(linhas, "pdm", "nome_do_pdm")
    for documento, dele in grupos.items():
        itens = [_item(do_grupo, de_todos[grupo], serie, nomes) for grupo, do_grupo in precos.por_grupo(dele).items()]
        compradores, ufs = _compradores(dele, com_pagina, lugar_de), _por_uf(dele)
        ultima = max(dele, key=lambda linha: (linha["data"] or "", linha["registro"]))  # o nome e a ressalva saem da mesma compra
        resumos[documento] = {
            "cnpj": documento, "cnpj_formatado": cnpj_formatado(documento), "nome": ultima["fornecedor_nome"],
            "ressalva": ultima["fornecedor_ressalva"], "registros": len(dele),
            "precos": sum(1 for linha in dele if precos.comparavel(linha)), "fora_das_estatisticas": precos.fora_das_estatisticas(dele),
            "compras": len({linha["compra"] for linha in dele}), "materiais": len({linha["pdm"] for linha in dele}),
            "codigos": len({linha["codigo"] for linha in dele}), "orgaos": len(compradores), "ufs": sum(1 for uf in ufs if uf["uf"]),
            "valores": valores, "por_uf": ufs, "por_esfera": _por_esfera(dele),
            "itens": sorted(itens, key=lambda item: (*ordem_alfabetica(item["material"], item["pdm"]), item["codigo"], item["unidade"])),
            "compradores": compradores, "registros_sem_comprador": sum(1 for linha in dele if linha["uasg"] is None),
            "periodo": _periodo(linha["data"] for linha in dele)}
    registros_sem_nome = Counter(linha["fornecedor_classe"] for linha in linhas if linha["fornecedor_classe"] != p.PESSOA_JURIDICA)
    dos_com_nome = sum(resumo["registros"] for resumo in resumos.values())
    indice = {
        "quem_entra": QUEM_ENTRA, "o_que_mostra": O_QUE_MOSTRA, "registros": len(linhas), "registros_com_nome": dos_com_nome,
        "registros_sem_nome": len(linhas) - dos_com_nome,
        "sem_nome": [{"classe": classe, "registros": registros_sem_nome[classe],
                      "fornecedores": None if sem_nome is None else sem_nome.get(classe, 0)}
                     for classe in p.MASCARADOS if classe in registros_sem_nome],
        "fornecedores": [{campo: resumo[campo] for campo in ("cnpj", "cnpj_formatado", "nome", "registros", "precos", "materiais", "orgaos",
                                                             "ufs", "periodo")}
                         for resumo in sorted(resumos.values(), key=lambda resumo: ordem_alfabetica(resumo["nome"], resumo["cnpj"]))]}
    if sum(classe["registros"] for classe in indice["sem_nome"]) != indice["registros_sem_nome"]:
        raise PerfilInvalido("Há registro com uma classe de fornecedor desconhecida")
    return indice, resumos
