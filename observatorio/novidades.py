"""Avisos de novos dados: o que mudou em cada publicação, em `dados/novidades.json`. O site monta o `feed.xml` a partir dele.

Cada geração acrescenta uma entrada, da mais nova para a mais antiga, com:

- as classes coletadas na rodada, separadas em novas e atualizadas, e as mantidas da versão anterior, só pelo código;
- as classes que saíram: foram pedidas, e a fonte não devolveu mais nenhum registro;
- quantos registros e materiais o acervo tem e a diferença para a versão anterior, no total e por classe atualizada;
- o mês do cadastro do CNPJ e, só se foram usados, o último mês do IPCA (`ipca`) e o período da ANP (`anp`).

O histórico vem da versão anterior, em que `novidades.json` é um dos anexos (`coletar.py`), e guarda no máximo MAXIMO_DE_ENTRADAS. Uma
versão antiga que ainda não o tinha também serve de base: a lista começa na rodada atual, com as diferenças certas, porque a contagem
de antes sai dos Parquet dela. Sem versão anterior, o site é trocado inteiro, e o histórico recomeça.

`atualizado_em` é a hora em que a coleta da rodada terminou, não a da geração: a mesma carga gera os mesmos bytes. O `id` é a data mais o
começo do SHA-256 do conteúdo da entrada. Ele é refeito na leitura, então uma entrada mexida não passa.

Nada aqui fala de fornecedor. Um pedido de retirada ou um nome que deixou de aparecer não vira novidade: dizer que houve um ajudaria a achar
quem foi.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from observatorio.exportar import Tratados

VERSAO = 1
MAXIMO_DE_ENTRADAS = 50
O_QUE_E = ("O que mudou em cada publicação, da mais nova para a mais antiga. A data é a do fim da coleta, em UTC. Classe é a do catálogo de "
           "materiais do governo federal.")

_HORA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_MES = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_DIA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_CAMPOS = {"id", "atualizado_em", "registros", "materiais", "periodo", "cadastro_do_cnpj", "versao_anterior", "classes_novas",
           "classes_atualizadas", "classes_mantidas", "classes_que_sairam"}
_DAS_SERIES = {"ipca": {"referencia"}, "anp": {"mes_min", "mes_max"}}  # só aparecem quando a geração usou a série
_DA_CLASSE = {"classe", "nome", "registros", "materiais"}
_DIFERENCAS = {"delta_registros", "delta_materiais"}


class NovidadesInvalidas(ValueError):
    """O histórico não tem a forma esperada. A mensagem diz o que está errado, sem o conteúdo."""


class UrlInvalida(ValueError):
    """O endereço do site não serve para o feed."""


# ---------- a entrada da rodada ----------

def resumir(linhas: Iterable[dict]) -> dict:
    """Registros e materiais, no total e por classe do catálogo. É o que se compara entre uma versão e outra."""
    classes: dict[int, dict] = {}
    materiais, registros = defaultdict(set), 0
    for linha in linhas:
        registros += 1
        materiais[linha["classe"]].add(linha["pdm"])
        classe = classes.setdefault(linha["classe"], {"nome": linha["nome_da_classe"], "registros": 0})
        classe["nome"] = classe["nome"] or linha["nome_da_classe"]
        classe["registros"] += 1
    return {"registros": registros, "materiais": len(set().union(*materiais.values())),
            "classes": {codigo: {**classes[codigo], "materiais": len(materiais[codigo])} for codigo in sorted(classes)}}


def _diferenca(agora: dict, antes: dict) -> dict:
    return {f"delta_{campo}": agora[campo] - antes[campo] for campo in ("registros", "materiais")}


def _identificar(dados: dict) -> str:
    canonico = json.dumps(dados, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    # Oito posições: onze algarismos seguidos num texto do site parecem um CPF, e a varredura pararia a geração.
    return f'{dados["atualizado_em"][:10]}-{hashlib.sha256(canonico.encode("utf-8")).hexdigest()[:8]}'


def entrada(tratados: Tratados, ipca: dict | None, anp: dict | None) -> dict:
    """O que esta rodada mudou. `ipca` e `anp` dizem o mês de referência e o período das séries usadas, ou são None."""
    agora, anterior = resumir(tratados.linhas), tratados.anterior
    antes = anterior.antes if anterior else {"registros": 0, "materiais": 0, "classes": {}}
    mantidas = sorted(anterior.origens) if anterior else []
    datas = [linha["data"] for linha in tratados.linhas if linha["data"]]

    def da_classe(codigo: int, resumo: dict) -> dict:
        return {"classe": codigo, **resumo["classes"][codigo]}

    coletadas = [codigo for codigo in agora["classes"] if codigo not in mantidas]
    dados = {
        "atualizado_em": tratados.carga.coleta_fim, "registros": agora["registros"], "materiais": agora["materiais"],
        "periodo": [min(datas), max(datas)] if datas else None, "cadastro_do_cnpj": tratados.cadastro,
        "versao_anterior": {"registros": antes["registros"], "materiais": antes["materiais"], **_diferenca(agora, antes)} if anterior else None,
        "classes_novas": [da_classe(codigo, agora) for codigo in coletadas if codigo not in antes["classes"]],
        "classes_atualizadas": [{**da_classe(codigo, agora), **_diferenca(agora["classes"][codigo], antes["classes"][codigo])}
                                for codigo in coletadas if codigo in antes["classes"]],
        "classes_mantidas": mantidas,
        "classes_que_sairam": [da_classe(codigo, antes) for codigo in antes["classes"] if codigo not in agora["classes"]],
        **({"ipca": ipca} if ipca else {}), **({"anp": anp} if anp else {})}
    return {"id": _identificar(dados), **dados}


def acumular(nova: dict, anteriores: Iterable[dict]) -> dict:
    """O documento inteiro, com a entrada nova na frente. A mesma entrada não aparece duas vezes."""
    entradas = [nova, *(antiga for antiga in anteriores if antiga["id"] != nova["id"])]
    return {"versao": VERSAO, "o_que_e": O_QUE_E, "maximo_de_entradas": MAXIMO_DE_ENTRADAS, "entradas": entradas[:MAXIMO_DE_ENTRADAS]}


def montar(tratados: Tratados) -> dict:
    """O histórico da versão anterior, se houver, com a rodada atual."""
    ipca = {"referencia": tratados.ipca.referencia} if tratados.ipca else None
    anp = {campo: tratados.anp.conteudo[campo] for campo in ("mes_min", "mes_max")} if tratados.anp else None
    return acumular(entrada(tratados, ipca, anp), tratados.anterior.novidades if tratados.anterior else ())


# ---------- conferência ----------

def _natural(valor) -> bool:
    return type(valor) is int and valor >= 0


def _mes(valor) -> bool:
    return isinstance(valor, str) and _MES.fullmatch(valor) is not None


def _instante(valor) -> bool:
    try:
        return isinstance(valor, str) and _HORA.fullmatch(valor) is not None and bool(datetime.fromisoformat(valor))
    except ValueError:
        return False


def _periodo(valor) -> bool:
    try:
        return valor is None or (isinstance(valor, list) and len(valor) == 2 and all(_DIA.fullmatch(dia) and date.fromisoformat(dia) for dia in valor)
                                 and valor[0] <= valor[1])
    except (TypeError, ValueError):
        return False


def _classes(lista, com_diferenca: bool = False) -> bool:
    campos = _DA_CLASSE | (_DIFERENCAS if com_diferenca else set())
    return isinstance(lista, list) and all(
        isinstance(item, dict) and set(item) == campos and _natural(item["classe"]) and (item["nome"] is None or isinstance(item["nome"], str))
        and _natural(item["registros"]) and _natural(item["materiais"])
        and (not com_diferenca or all(type(item[campo]) is int for campo in _DIFERENCAS)) for item in lista)


def _entrada_certa(item) -> bool:
    if not isinstance(item, dict) or not _CAMPOS <= set(item) <= _CAMPOS | set(_DAS_SERIES):
        return False
    antes, mantidas = item["versao_anterior"], item["classes_mantidas"]
    if not (_instante(item["atualizado_em"]) and _natural(item["registros"]) and _natural(item["materiais"]) and _periodo(item["periodo"])
            and (item["cadastro_do_cnpj"] is None or _mes(item["cadastro_do_cnpj"]))
            and _classes(item["classes_novas"]) and _classes(item["classes_atualizadas"], com_diferenca=True) and _classes(item["classes_que_sairam"])
            and isinstance(mantidas, list) and all(map(_natural, mantidas))
            and all(isinstance(item[serie], dict) and set(item[serie]) == campos and all(map(_mes, item[serie].values()))
                    for serie, campos in _DAS_SERIES.items() if serie in item)):
        return False
    codigos = [classe["classe"] for campo in ("classes_novas", "classes_atualizadas", "classes_que_sairam") for classe in item[campo]] + mantidas
    if len(set(codigos)) != len(codigos):
        return False
    if antes is None:
        com_o_anterior = not (item["classes_atualizadas"] or item["classes_que_sairam"] or mantidas)
    else:
        com_o_anterior = isinstance(antes, dict) and set(antes) == {"registros", "materiais"} | _DIFERENCAS \
            and _natural(antes["registros"]) and _natural(antes["materiais"]) and all(type(antes[campo]) is int for campo in _DIFERENCAS) \
            and {campo: antes[campo] for campo in _DIFERENCAS} == _diferenca(item, antes)
    return com_o_anterior and item["id"] == _identificar({campo: valor for campo, valor in item.items() if campo != "id"})


def conferir(conteudo) -> tuple[dict, ...]:
    """As entradas de um documento de `acumular`, com a forma de cada campo conferida e o `id` refeito."""
    if not isinstance(conteudo, dict) or set(conteudo) != {"versao", "o_que_e", "maximo_de_entradas", "entradas"} \
            or type(conteudo["versao"]) is not int or conteudo["versao"] != VERSAO:
        raise NovidadesInvalidas("O histórico de novidades não é deste formato")
    entradas = conteudo["entradas"]
    if not isinstance(entradas, list) or not 0 < len(entradas) <= MAXIMO_DE_ENTRADAS or not all(map(_entrada_certa, entradas)):
        raise NovidadesInvalidas("O histórico de novidades está vazio, passa do máximo ou tem uma entrada fora do formato")
    if len({item["id"] for item in entradas}) != len(entradas):
        raise NovidadesInvalidas("O histórico de novidades tem uma entrada repetida")
    return tuple(entradas)


# ---------- endereço do site ----------

_PARTE_DO_DOMINIO = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
_URL_BASE = re.compile(rf"https://({_PARTE_DO_DOMINIO}(?:\.{_PARTE_DO_DOMINIO})+)((?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)*)/?", re.IGNORECASE | re.ASCII)


def url_base_valida(valor: str | None) -> str | None:
    """O endereço público do site, sem a barra do fim e com o domínio em minúsculas. None continua None.

    Só https, com domínio e pastas simples: sem usuário, porta, consulta nem trecho. Ele entra nos identificadores do feed, então mudar o
    endereço faz o leitor de feeds mostrar as entradas de novo.
    """
    if valor is None:
        return None
    achado = _URL_BASE.fullmatch(valor)
    if not achado:
        raise UrlInvalida("O endereço do site precisa ser https, com o domínio e, se houver, as pastas")
    return f"https://{achado[1].lower()}{achado[2]}"
