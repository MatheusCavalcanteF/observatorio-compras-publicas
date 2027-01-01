"""Arquivos de dados da primeira versão, sempre já mascarados, e as conferências antes de publicar.

Dentro da pasta do site, em `dados/`:

- `parquet/classe-<classe>/<ano>.parquet`: todas as linhas, com as colunas do esquema do plano;
- `pdm/<pdm>.json`: o resumo que a página do material mostra, por código e unidade;
- `csv/<pdm>.csv`: as compras do material para abrir em planilha, até LINHAS_NO_CSV;
- `indice.json`: o índice da busca;
- `qualidade.json`: o indicador de qualidade dos dados publicados (`qualidade.py`);
- `orgaos.json` e `orgao/<uasg>.json`: o índice das unidades compradoras e o que a página de cada uma mostra, com a
  comparação com órgãos parecidos (`orgaos.py`);
- `fornecedores.json` e `fornecedor/<cnpj>.json`: o índice das pessoas jurídicas que aparecem com nome, com a contagem de quem não
  aparece, e o que a página de cada uma mostra (`perfil_fornecedor.py`);
- `novidades.json`: o que mudou em cada publicação, com o histórico da versão anterior (`novidades.py`);
- `ipca.json`: a série usada para corrigir os preços, só na geração com `--ipca` (`ipca.py`);
- `anp.json`: os resumos dos preços de bomba, só na geração com `--anp` (`referencias.py`);
- `conciliacao.json`: por PDM, registros e valor (preço vezes quantidade) antes e depois;
- `manifesto.json`: tamanho e SHA-256 de cada um dos arquivos acima.

Três conferências param a geração: a conciliação que não fecha, um nome ou documento de fornecedor
mascarado em qualquer arquivo e o site maior que o teto. Os arquivos não trazem a hora em que foram
gerados, só a da coleta: a mesma carga gera os mesmos bytes.

Com classes mantidas de uma versão anterior (`acervo.py`), cada classe tem a própria data de coleta e o próprio
cadastro. A conciliação compara a parte mantida com o que a versão anterior declarou e diz, por PDM, de onde
veio cada um; o manifesto lista a origem de cada classe.

Com a série do IPCA, os resumos e o CSV trazem os preços corrigidos ao lado dos da época. O Parquet e a conciliação têm só o
preço da compra, com ou sem ela.

Com a série da ANP, o resumo dos códigos de combustível traz a comparação com o preço de bomba. Ela usa o preço da época e não muda nenhum
outro número: o CSV, o Parquet e a conciliação são os mesmos com ou sem ela.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from functools import cached_property
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import pyarrow as pa
import pyarrow.parquet as pq

from investigacao import estatistica
from investigacao.m09_prova_de_conceito import ESFERAS, FONTE, MINIMO_POR_MES, link_da_compra, por_mes
from investigacao.texto import gerar_csv
from observatorio import novidades, orgaos, perfil_fornecedor, precos, qualidade
from observatorio.fornecedores import CadastroDoMes, Fornecedores, Guarda, aplicar, quem_fornece
from observatorio.ipca import Serie
from observatorio.referencias import SerieDaAnp, comparar_grupo
from observatorio.retiradas import NENHUMA, Retiradas

VERSAO = 1
TETO_DO_SITE = 800_000_000  # bytes; o GitHub Pages aceita 1 GB publicado
LINHAS_NO_CSV = 2_000
COMPRAS_RECENTES = 20
MINIMO_PARA_QUARTIS = precos.MINIMO_PARA_QUARTIS  # com menos preços que isto, só a mediana; vale também para os gráficos
FAIXAS_DA_DISTRIBUICAO = 20
SEM_DATA = "sem-data"
DA_COLETA, DA_VERSAO_ANTERIOR = "coleta", "versão anterior"
MARCA_OMITIDA = "omitida: pode identificar o fornecedor"

ESQUEMA = pa.schema([
    ("registro", pa.int64()), ("item", pa.string()), ("compra", pa.string()), ("codigo", pa.int64()),
    ("pdm", pa.string()), ("classe", pa.int64()), ("data", pa.date32()), ("preco", pa.float64()),
    ("quantidade", pa.float64()), ("unidade", pa.string()), ("uf", pa.string()), ("municipio", pa.int64()),
    ("uasg", pa.string()), ("orgao", pa.int64()), ("esfera", pa.string()), ("poder", pa.string()),
    ("marca", pa.string()), ("criterio", pa.string()), ("unidade_a_conferir", pa.bool_()),
    ("valor_atipico", pa.bool_()), ("fornecedor_classe", pa.string()), ("fornecedor_documento", pa.string()),
    ("fornecedor_nome", pa.string())])
assert tuple(ESQUEMA.names) == precos.COLUNAS

_COMPRA = re.compile(r"[0-9]{17}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# Uma soma de R$ 10 bilhões tem 11 algarismos antes do ponto, o tamanho de um CPF. A exceção exige a parte decimal.
_SOMA = re.compile(r"-?[0-9]+\.[0-9]+")
CAMPOS_DE_SOMA = ("valor", "valor_de_entrada", "valor_gravado")
# No CSV, preços e quantidades com muitas casas decimais podem ter 11 algarismos após a vírgula. A exceção vale só
# nas colunas numéricas conhecidas e exige a vírgula decimal: inteiros de 11 dígitos e textos continuam sendo varridos.
_DECIMAL_BRASILEIRO = re.compile(r"-?[0-9]+,[0-9]+")
COLUNAS_DECIMAIS_DO_CSV = frozenset(("preco_unitario", "quantidade", "preco_corrigido_ipca"))


class ConciliacaoAberta(RuntimeError):
    """Registros ou valores gravados não batem com os lidos."""


class DadoPessoalNaSaida(RuntimeError):
    """Um arquivo gerado traz nome ou documento de fornecedor mascarado."""


class SiteGrandeDemais(RuntimeError):
    """O site gerado passa do teto de tamanho."""


@dataclass(frozen=True)
class Carga:
    """Registros brutos de uma coleta e de onde vieram. Os totais são os que a fonte informou.

    `classes` são as pedidas inteiras, com todos os PDMs ativos. Só elas substituem a classe de uma versão anterior.
    """
    lotes: list[list[dict]]
    coleta_inicio: str
    coleta_fim: str
    totais_por_pdm: dict[str, int] = field(default_factory=dict)
    totais_por_codigo: dict[int, int] = field(default_factory=dict)
    fonte: str = FONTE
    classes: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Origem:
    """De que coleta vêm os registros de uma classe e em que mês do cadastro quem tem nome nela foi conferido."""
    fonte: str
    coleta_inicio: str
    coleta_fim: str
    cadastro: str | None
    totais_por_pdm: dict[str, int]
    totais_por_codigo: dict[int, int]


@dataclass(frozen=True)
class Anterior:
    """Uma versão anterior já conferida, lida por `acervo.py`. As linhas já vêm mascaradas.

    `sha256` é o do índice da versão. `distintos` tem os fornecedores distintos sem nome, por código e unidade.
    `conciliacao` é a linha de cada PDM na conciliação que a versão publicou. Depois de juntada com uma coleta,
    só ficam as classes mantidas; `substituidas` são as outras e `perderam_o_nome`, a contagem de `mascarar_mantidas`.
    `com_retiradas` diz se a versão foi feita com pedidos de retirada, sem dizer quais.
    `antes` são as contagens da versão inteira, com as classes que a coleta depois substitui, e `novidades`, o histórico que ela traz.
    Uma versão antiga não tem histórico.
    """
    sha256: str
    linhas: list[dict]
    origens: dict[int, Origem]
    distintos: dict[tuple[int, str], dict[str, int]]
    conciliacao: dict[str, dict]
    com_retiradas: bool = False
    substituidas: frozenset[int] = frozenset()
    perderam_o_nome: dict[str, int] = field(default_factory=dict)
    antes: dict = field(default_factory=lambda: novidades.resumir(()))
    novidades: tuple[dict, ...] = ()


@dataclass(frozen=True)
class Tratados:
    """O que vai para os arquivos: linhas já mascaradas, a origem de cada classe e a guarda do que não pode sair.

    `linhas` tem as da coleta e as mantidas de `anterior`, se houver. `ipca` é a série da correção pela inflação e `anp`, a dos preços de
    bomba, se a geração as usa.
    """
    carga: Carga
    juncao: dict
    linhas: list[dict]
    fornecedores: Fornecedores
    cadastro: str | None
    origens: dict[int, Origem]
    anterior: Anterior | None = None
    retiradas: Retiradas = NENHUMA
    ipca: Serie | None = None
    anp: SerieDaAnp | None = None

    @cached_property
    def nomes_dos_materiais(self) -> dict[str, str | None]:
        return precos.nomes_por_codigo(self.linhas, "pdm", "nome_do_pdm")

    @cached_property
    def nomes_das_classes(self) -> dict[int, str | None]:
        return precos.nomes_por_codigo(self.linhas, "classe", "nome_da_classe")


def tratar(carga: Carga, cadastro: CadastroDoMes, retiradas: Retiradas = NENHUMA) -> Tratados:
    juncao = precos.juntar(carga.lotes)
    linhas = precos.tratar(juncao["registros"])
    fornecedores = aplicar(linhas, juncao["registros"], cadastro, retiradas)
    origem = Origem(carga.fonte, carga.coleta_inicio, carga.coleta_fim, cadastro.mes, carga.totais_por_pdm, carga.totais_por_codigo)
    return Tratados(carga, juncao, linhas, fornecedores, cadastro.mes, {linha["classe"]: origem for linha in linhas},
                    retiradas=retiradas)


def procedencia(tratados: Tratados) -> dict:
    """De onde vêm os dados, como sai no índice da busca, na conciliação e no manifesto.

    Com classes mantidas, o intervalo da coleta cobre as duas partes. O mês do cadastro só sai em
    `cadastro_do_cnpj` se for o mesmo em todas as classes; `cadastros_do_cnpj` traz todos.
    """
    carga, anterior = tratados.carga, tratados.anterior
    dados = {"versao": VERSAO, "fonte": carga.fonte, "coleta_inicio": carga.coleta_inicio, "coleta_fim": carga.coleta_fim,
             "cadastro_do_cnpj": tratados.cadastro, "periodo": _periodo(tratados.linhas)}
    if anterior is None:
        return dados
    cadastros = {tratados.cadastro} | {origem.cadastro for origem in anterior.origens.values()}
    return {**dados,
            "coleta_inicio": min([carga.coleta_inicio, *(origem.coleta_inicio for origem in anterior.origens.values())]),
            "coleta_fim": max([carga.coleta_fim, *(origem.coleta_fim for origem in anterior.origens.values())]),
            "cadastro_do_cnpj": tratados.cadastro if len(cadastros) == 1 else None,
            "cadastros_do_cnpj": sorted(cadastros - {None}),
            "versao_anterior": {"sha256": anterior.sha256, "classes": len(anterior.origens), "registros": len(anterior.linhas)}}


def gravar_json(caminho: Path, conteudo) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    texto = json.dumps(conteudo, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    caminho.write_text(texto + "\n", encoding="utf-8", newline="\n")


def link_seguro(compra) -> str | None:
    """Endereço da compra no domínio oficial, ou None se o identificador não tem exatamente 17 dígitos."""
    if not isinstance(compra, str) or not _COMPRA.fullmatch(compra):
        return None
    return link_da_compra({"idCompraItem": compra + "00000"})


def _periodo(linhas: list[dict]) -> list[str] | None:
    datas = [linha["data"] for linha in linhas if linha["data"]]
    return [min(datas), max(datas)] if datas else None


_preco = precos.arredondar_preco


# ---------- resumo por material ----------

def distribuicao(linhas: list[dict], limites: tuple[float | None, float | None] | None) -> dict | None:
    """Contagem por faixa de preço, em escala de proporção: [dentro da faixa, valores atípicos].

    O eixo cobre os limites da regra com folga; a primeira e a última faixa juntam o que passa dele.
    """
    valores = sorted(linha["preco"] for linha in linhas)
    if len(valores) < MINIMO_PARA_QUARTIS or valores[0] == valores[-1]:
        return None
    baixo, alto = estatistica.extremos_do_eixo(valores, limites)
    if math.log(alto) <= math.log(baixo):  # preços tão próximos que têm o mesmo logaritmo
        return None
    cortes = estatistica.limites_das_faixas(baixo, alto, FAIXAS_DA_DISTRIBUICAO)
    faixas = [[0, 0] for _ in range(FAIXAS_DA_DISTRIBUICAO)]
    for linha in linhas:
        faixas[estatistica.faixa_do_preco(linha["preco"], cortes)][1 if linha["valor_atipico"] else 0] += 1
    # O eixo vai sem arredondar: o site refaz os mesmos cortes a partir dele.
    return {"eixo": [baixo, alto], "abaixo": valores[0] < baixo, "acima": valores[-1] > alto,
            "faixas": faixas}


def _meses(linhas: list[dict]) -> list[dict]:
    saida = []
    for mes in por_mes([linha for linha in linhas if linha["data"]]):
        quartis = mes["n"] >= MINIMO_POR_MES
        saida.append({"mes": mes["mes"], "precos": mes["n"], "q1": _preco(mes["q1"]) if quartis else None,
                      "mediana": _preco(mes["mediana"]), "q3": _preco(mes["q3"]) if quartis else None})
    return saida


def _ufs(linhas: list[dict]) -> list[dict]:
    por_uf = defaultdict(list)
    for linha in linhas:
        por_uf[linha["uf"]].append(linha["preco"])
    return [{"uf": uf, "precos": len(valores), "mediana": _preco(estatistica.quantil(sorted(valores), 0.5))}
            for uf, valores in sorted(por_uf.items(), key=lambda par: (-len(par[1]), par[0] or "ZZ"))]


def _recentes(linhas: list[dict]) -> list[dict]:
    return sorted(linhas, key=lambda linha: (linha["data"] or "", linha["registro"]), reverse=True)


def _compra(linha: dict) -> dict:
    return {"data": linha["data"], "preco": linha["preco"], "quantidade": linha["quantidade"],
            "orgao": linha["nome_da_unidade_compradora"], "municipio": linha["nome_do_municipio"], "uf": linha["uf"],
            "esfera": linha["esfera"], "marca": linha["marca"], "marca_omitida": linha["marca_omitida"],
            "criterio": linha["criterio"], "valor_atipico": linha["valor_atipico"],
            "unidade_a_conferir": linha["unidade_a_conferir"], "motivo_da_unidade": linha["motivo_da_unidade"],
            **({"outro_patamar": True} if linha["outro_patamar"] else {}),
            "fornecedor": {"classe": linha["fornecedor_classe"], "nome": linha["fornecedor_nome"],
                           "documento": linha["fornecedor_documento"]},
            "compra": linha["compra"], "link": link_seguro(linha["compra"])}


def _resumo_dos_precos(valores: list[float]) -> dict | None:
    if not valores:
        return None
    r = estatistica.resumo(valores)
    quartis = r["n"] >= MINIMO_PARA_QUARTIS
    return {"precos": r["n"], "minimo": r["minimo"], "q1": _preco(r["q1"]) if quartis else None, "mediana": _preco(r["mediana"]),
            "q3": _preco(r["q3"]) if quartis else None, "maximo": r["maximo"]}


def _corrigido(comparaveis: list[dict], serie: Serie) -> dict:
    """Os mesmos preços em valores do mês de referência. Os que não têm correção só são contados."""
    corrigidas = [{**linha, "preco": valor} for linha in comparaveis if (valor := serie.corrigir(linha["preco"], linha["data"])) is not None]
    resumo = _resumo_dos_precos([linha["preco"] for linha in corrigidas])
    if resumo:
        resumo.update(minimo=_preco(resumo["minimo"]), maximo=_preco(resumo["maximo"]))
    return {"resumo": resumo, "sem_correcao": serie.contar(linha["data"] for linha in comparaveis)["sem_correcao"], "por_mes": _meses(corrigidas)}


def resumo_do_ipca(linhas: list[dict], serie: Serie) -> dict:
    """O mês de referência e quantos dos preços usados nas estatísticas têm correção."""
    contagem = serie.contar(linha["data"] for linha in linhas if precos.comparavel(linha))
    return {"referencia": serie.referencia, "precos_corrigidos": contagem["corrigidos"], "sem_correcao": contagem["sem_correcao"]}


def resumo_da_anp(linhas: list[dict], serie: SerieDaAnp) -> dict:
    """De onde vêm os preços de bomba e quantas compras dos códigos de combustível foram comparadas com eles."""
    grupos = [grupo for (codigo, unidade), do_grupo in precos.por_grupo(linhas).items()
              if (grupo := comparar_grupo(codigo, unidade, [linha for linha in do_grupo if precos.comparavel(linha)], serie))]
    comparados = sum(grupo.get("comparados", 0) for grupo in grupos)
    return {**serie.procedencia(), "precos_comparados": comparados,
            "precos_sem_referencia": sum(grupo["precos"] for grupo in grupos) - comparados}


def resumo_da_unidade(unidade: str, linhas: list[dict], fornecedores: Fornecedores, serie: Serie | None = None,
                      anp: SerieDaAnp | None = None) -> dict:
    """Tudo o que a página mostra de um código numa unidade. Só preço comparável entra nas contas.

    As marcas e a regra de valor atípico usam o preço da época, com ou sem `serie`.
    """
    comparaveis = [linha for linha in linhas if precos.comparavel(linha)]
    valores = [linha["preco"] for linha in comparaveis]
    limites = estatistica.limites_de_valor_atipico(valores, precos.MULTIPLO)
    bomba = comparar_grupo(linhas[0]["codigo"], unidade, comparaveis, anp) if anp else None
    return {
        "unidade": unidade, "registros": len(linhas), "fora_das_estatisticas": precos.fora_das_estatisticas(linhas),
        "cobertura": {"unidades": len({l["uasg"] for l in comparaveis if orgaos.codigo_valido(l["uasg"])}),
                      "periodo": _periodo(comparaveis), "sem_data": sum(not l["data"] for l in comparaveis),
                      "sem_uasg": sum(not orgaos.codigo_valido(l["uasg"]) for l in comparaveis)},
        "resumo": _resumo_dos_precos(valores), **({"corrigido": _corrigido(comparaveis, serie)} if serie and comparaveis else {}),
        "faixa_da_regra": [None if limite is None else _preco(limite) for limite in limites] if limites else None,
        "valores_atipicos": sum(1 for linha in comparaveis if linha["valor_atipico"]) if limites else None,
        "unidades_a_conferir": sum(1 for linha in comparaveis if linha["unidade_a_conferir"]) if limites else None,
        **precos.dispersao(valores),
        "distribuicao": distribuicao(comparaveis, limites), "por_mes": _meses(comparaveis), "por_uf": _ufs(comparaveis),
        **({"anp": bomba} if bomba else {}),
        "quem_fornece": quem_fornece(comparaveis, fornecedores) if comparaveis else None,
        "compras_recentes": [_compra(linha) for linha in _recentes(linhas)[:COMPRAS_RECENTES]],
    }


def resumo_do_material(pdm: str, linhas: list[dict], tratados: Tratados) -> dict:
    origem = tratados.origens[linhas[0]["classe"]]
    por_codigo = defaultdict(list)
    for linha in linhas:
        por_codigo[linha["codigo"]].append(linha)
    codigos = []
    for codigo, do_codigo in sorted(por_codigo.items(), key=lambda par: (-len(par[1]), par[0])):
        grupos = sorted(precos.por_grupo(do_codigo).items(), key=lambda par: (-len(par[1]), par[0]))
        codigos.append({"codigo": codigo, "descricao": precos.nomes_por_codigo(do_codigo, "codigo", "descricao")[codigo],
                        "registros": len(do_codigo), "registros_na_fonte": origem.totais_por_codigo.get(codigo),
                        "unidades": [resumo_da_unidade(unidade, grupo, tratados.fornecedores, tratados.ipca, tratados.anp)
                                     for (_, unidade), grupo in grupos]})
    com_a_bomba = any("anp" in unidade for codigo in codigos for unidade in codigo["unidades"])
    classe = linhas[0]["classe"]
    return {"versao": VERSAO, "pdm": pdm, "nome": linhas[0]["nome_do_pdm"] or tratados.nomes_dos_materiais[pdm], "classe": classe,
            "nome_da_classe": linhas[0]["nome_da_classe"] or tratados.nomes_das_classes[classe],
            "fonte": origem.fonte, "coleta": origem.coleta_fim[:10],
            "cadastro_do_cnpj": origem.cadastro, "periodo": _periodo(linhas), "registros": len(linhas),
            "registros_na_fonte": origem.totais_por_pdm.get(pdm), "linhas_no_csv": min(len(linhas), LINHAS_NO_CSV),
            **({"ipca": resumo_do_ipca(linhas, tratados.ipca)} if tratados.ipca else {}),
            **({"anp": resumo_da_anp(linhas, tratados.anp)} if com_a_bomba else {}),
            "codigos": codigos}


# ---------- órgãos ----------

def _compra_com_o_material(linha: dict, sem: tuple[str, ...], nomes: dict[str, str | None]) -> dict:
    """Uma compra na página de um órgão ou de um fornecedor: no lugar do que a página já diz de quem é, o material."""
    compra = {campo: valor for campo, valor in _compra(linha).items() if campo not in sem}
    return {"pdm": linha["pdm"], "material": linha["nome_do_pdm"] or nomes[linha["pdm"]], "codigo": linha["codigo"],
            "unidade": linha["unidade"], **compra}


def _procedencia_das_linhas(linhas: list[dict], tratados: Tratados) -> dict:
    """De onde vêm os registros de um órgão ou de um fornecedor, que podem ser de classes coletadas em dias diferentes."""
    origens = [tratados.origens[classe] for classe in sorted({linha["classe"] for linha in linhas})]
    cadastros = {origem.cadastro for origem in origens}
    return {"versao": VERSAO, "fonte": tratados.carga.fonte, "coleta_inicio": min(origem.coleta_inicio for origem in origens),
            "coleta_fim": max(origem.coleta_fim for origem in origens),
            "cadastro_do_cnpj": origens[0].cadastro if len(cadastros) == 1 else None,
            **({"cadastros_do_cnpj": sorted(cadastros - {None})} if len(cadastros) > 1 else {}), "periodo": _periodo(linhas)}


def gravar_orgaos(tratados: Tratados, coleta_de: dict[int, str], pasta: Path, de_onde: dict) -> dict[Path, int]:
    """O índice e um arquivo por unidade compradora com página. Devolve os registros de cada arquivo."""
    indice, resumos = orgaos.calcular(tratados.linhas, coleta_de, tratados.ipca)
    gravar_json(pasta / "dados" / "orgaos.json", {**de_onde, **indice})
    registros_de, linhas_de = {}, qualidade.agrupar(tratados.linhas, "uasg")
    for uasg, resumo in resumos.items():
        if not orgaos.codigo_valido(uasg):
            raise ValueError("Há uma unidade compradora com código fora do formato")
        destino, linhas = pasta / "dados" / "orgao" / f"{uasg}.json", linhas_de[uasg]
        gravar_json(destino, {**_procedencia_das_linhas(linhas, tratados), **resumo, "compras_recentes": [
            _compra_com_o_material(linha, ("orgao", "municipio", "uf", "esfera"), tratados.nomes_dos_materiais)
            for linha in _recentes(linhas)[:COMPRAS_RECENTES]]})
        registros_de[destino] = len(linhas)
    return registros_de


# ---------- fornecedores com nome ----------

def gravar_fornecedores(tratados: Tratados, com_pagina: Collection[str], pasta: Path, de_onde: dict) -> dict[Path, int]:
    """O índice e um arquivo por fornecedor com nome. `com_pagina` são as unidades compradoras com arquivo próprio.

    Quantos fornecedores distintos estão sem nome só se sabe quando não há classe mantida: a versão anterior não guarda o identificador
    de quem está sem nome (`acervo.py`).
    """
    ha_mantidas = tratados.anterior is not None and bool(tratados.anterior.linhas)
    sem_nome = None if ha_mantidas else Counter(publico["classe"] for publico in tratados.fornecedores.publicos)
    indice, resumos = perfil_fornecedor.calcular(tratados.linhas, com_pagina, sem_nome, tratados.ipca)
    gravar_json(pasta / "dados" / "fornecedores.json", {**de_onde, **indice})
    registros_de, linhas_de = {}, perfil_fornecedor.com_nome(tratados.linhas)
    for documento, resumo in resumos.items():
        destino, linhas = pasta / "dados" / "fornecedor" / f"{documento}.json", linhas_de[documento]
        gravar_json(destino, {**_procedencia_das_linhas(linhas, tratados), **resumo, "compras_recentes": [
            _compra_com_o_material(linha, ("fornecedor",), tratados.nomes_dos_materiais)
            for linha in _recentes(linhas)[:COMPRAS_RECENTES]]})
        registros_de[destino] = len(linhas)
    return registros_de


# ---------- CSV ----------

COLUNAS_DO_CSV = ("data", "codigo", "descricao", "unidade", "preco_unitario", "quantidade", "valor_atipico",
                  "unidade_a_conferir", "outro_patamar", "criterio_de_julgamento", "orgao", "municipio", "uf", "esfera", "marca",
                  "fornecedor", "documento_do_fornecedor", "classe_do_fornecedor", "compra", "origem", "registro")
COLUNAS_DO_IPCA = ("preco_corrigido_ipca", "ipca_referencia")  # só na geração com a série
_MARCACAO = {True: "sim", False: "não", None: "não avaliado"}


def decimal_brasileiro(valor: float | None) -> str:
    """O número inteiro, com vírgula decimal e sem notação científica, para a planilha em português."""
    return "" if valor is None else f"{Decimal(repr(valor)):f}".removesuffix(".0").replace(".", ",")


def csv_do_material(linhas: list[dict], serie: Serie | None = None) -> str:
    """As compras mais recentes primeiro. Identificador longo leva um texto antes, para a planilha não o arredondar.

    Com `serie`, as duas últimas colunas trazem o preço corrigido e o mês dele, vazias em quem não tem correção e em quem fica
    fora das estatísticas: no maior desconto, por exemplo, o campo pode nem ser um preço.
    """
    def do_ipca(linha: dict) -> list[str]:
        corrigido = serie.corrigir(linha["preco"], linha["data"]) if precos.comparavel(linha) else None
        return ["", ""] if corrigido is None else [decimal_brasileiro(_preco(corrigido)), serie.referencia]

    corpo = [[linha["data"], linha["codigo"], linha["descricao"], linha["unidade"], decimal_brasileiro(linha["preco"]),
              decimal_brasileiro(linha["quantidade"]), _MARCACAO[linha["valor_atipico"]],
              _MARCACAO[linha["unidade_a_conferir"]], _MARCACAO[linha["outro_patamar"]], linha["criterio"], linha["nome_da_unidade_compradora"],
              linha["nome_do_municipio"], linha["uf"], ESFERAS.get(linha["esfera"], "Não informada"),
              MARCA_OMITIDA if linha["marca_omitida"] else linha["marca"], linha["fornecedor_nome"] or linha["fornecedor_classe"],
              f'CNPJ {linha["fornecedor_documento"]}' if linha["fornecedor_documento"] else "", linha["fornecedor_classe"],
              f'compra {linha["compra"]}', link_seguro(linha["compra"]), linha["registro"], *(do_ipca(linha) if serie else [])]
             for linha in _recentes(linhas)[:LINHAS_NO_CSV]]
    return gerar_csv([*COLUNAS_DO_CSV, *(COLUNAS_DO_IPCA if serie else ())], corpo)


# ---------- gravação ----------

def _ano(linha: dict) -> str:
    return linha["data"][:4] if linha["data"] else SEM_DATA


def partes_do_parquet(linhas: list[dict]) -> dict[str, list[dict]]:
    """As linhas de cada Parquet, na ordem do tratamento, pelo caminho dele no site: um arquivo por classe e ano."""
    partes = defaultdict(list)
    for linha in linhas:
        partes[f'dados/parquet/classe-{linha["classe"]}/{_ano(linha)}.parquet'].append(linha)
    return partes


def tabela_do_parquet(linhas: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(
        [{**{coluna: linha[coluna] for coluna in precos.COLUNAS},
          "data": date.fromisoformat(linha["data"]) if linha["data"] else None} for linha in linhas], schema=ESQUEMA)


def gravar_parquet(pasta: Path, linhas: list[dict]) -> dict[Path, int]:
    """Grava os Parquet. Devolve quantas linhas foram para cada um."""
    gravados = {}
    for relativo, parte in partes_do_parquet(linhas).items():
        caminho = pasta / relativo
        caminho.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(tabela_do_parquet(parte), caminho, compression="zstd", compression_level=9)
        gravados[caminho] = len(parte)
    return gravados


def _filtros(linhas: list[dict], locais: dict) -> list:
    """Só preços das estatísticas. A UASG entra apenas quando o preço também serve para comparar órgãos."""
    def oferta(linha, anonimos):
        uasg = linha["uasg"] if orgaos.comparavel(linha) else None
        esfera, uf = locais.get(uasg, (None, None))
        if uasg and not orgaos.codigo_valido(uasg):  # conta como par, sem publicar o código
            uasg = anonimos.setdefault(uasg, -1 - len(anonimos))
        if esfera and esfera not in ESFERAS:  # preservar igualdade sem exportar texto livre
            esfera = anonimos.setdefault(("esfera", esfera), -1 - len(anonimos))
        return [linha["preco"], linha["uf"], linha["data"], linha["quantidade"], uasg, esfera, uf]

    grupos = precos.por_grupo([linha for linha in linhas if precos.comparavel(linha)])
    saida = []
    for (codigo, unidade), grupo in sorted(grupos.items()):
        anonimos = {}
        saida.append([codigo, unidade, [oferta(linha, anonimos) for linha in sorted(grupo, key=lambda l: l["preco"])]])
    return saida


def gravar_dados(tratados: Tratados, pasta: Path) -> dict:
    """Grava tudo de `dados/`, confere a conciliação e fecha com o manifesto. Devolve a conciliação."""
    por_pdm = defaultdict(list)
    for linha in tratados.linhas:
        por_pdm[linha["pdm"]].append(linha)
    registros_de = gravar_parquet(pasta, tratados.linhas)
    locais = {u: (qualidade.mais_recente(g, "esfera"), qualidade.mais_recente(g, "uf"))
              for u, g in qualidade.agrupar(tratados.linhas, "uasg").items() if u is not None}
    materiais = []
    for pdm, linhas in sorted(por_pdm.items(), key=lambda par: int(par[0])):
        material = resumo_do_material(pdm, linhas, tratados)
        no_json = sum(unidade["registros"] for codigo in material["codigos"] for unidade in codigo["unidades"])
        if no_json != len(linhas):
            raise ConciliacaoAberta(f"PDM {pdm}: o resumo por código e unidade não soma os registros")
        destino_json = pasta / "dados" / "pdm" / f"{pdm}.json"
        material["filtros"] = _filtros(linhas, locais)
        gravar_json(destino_json, material)
        destino_csv = pasta / "dados" / "csv" / f"{pdm}.csv"
        destino_csv.parent.mkdir(parents=True, exist_ok=True)
        destino_csv.write_text(csv_do_material(linhas, tratados.ipca), encoding="utf-8-sig", newline="")
        registros_de.update({destino_json: len(linhas), destino_csv: min(len(linhas), LINHAS_NO_CSV)})
        materiais.append({"pdm": pdm, "nome": material["nome"], "classe": material["classe"],
                          "nome_da_classe": material["nome_da_classe"], "registros": len(linhas),
                          "codigos": [codigo["codigo"] for codigo in material["codigos"]]})
    de_onde = procedencia(tratados)
    gravar_json(pasta / "dados" / "indice.json", {**de_onde, "registros": len(tratados.linhas), "materiais": materiais})
    coleta_de = {classe: origem.coleta_fim for classe, origem in tratados.origens.items()}
    gravar_json(pasta / "dados" / "qualidade.json", {**de_onde, **qualidade.calcular(tratados.linhas, coleta_de)})
    dos_orgaos = gravar_orgaos(tratados, coleta_de, pasta, de_onde)
    registros_de.update(dos_orgaos)
    registros_de.update(gravar_fornecedores(tratados, {caminho.stem for caminho in dos_orgaos}, pasta, de_onde))
    gravar_json(pasta / "dados" / "novidades.json", novidades.montar(tratados))
    if tratados.ipca:
        gravar_json(pasta / "dados" / "ipca.json", tratados.ipca.publicavel())
    if tratados.anp:
        gravar_json(pasta / "dados" / "anp.json", tratados.anp.conteudo)
    conciliacao = conciliar(tratados, pasta)
    gravar_json(pasta / "dados" / "conciliacao.json", {**de_onde, **conciliacao})
    if not conciliacao["fechou"]:
        abertos = [linha["pdm"] for linha in conciliacao["por_pdm"] if not linha["fechou"]]
        raise ConciliacaoAberta(f"A conciliação não fechou em {len(abertos)} PDM(s): {', '.join(abertos[:10])}")
    gravar_manifesto(tratados, pasta, de_onde, registros_de)
    return conciliacao


def sha256(caminho: Path) -> str:
    with caminho.open("rb") as arquivo:
        return hashlib.file_digest(arquivo, "sha256").hexdigest()


def _origem_das_classes(tratados: Tratados, nomes: dict[int, str]) -> list[dict]:
    registros = Counter(linha["classe"] for linha in tratados.linhas)
    return [{"classe": classe, "nome_da_classe": nomes[classe],
             "origem": DA_VERSAO_ANTERIOR if classe in tratados.anterior.origens else DA_COLETA,
             "coleta_inicio": origem.coleta_inicio, "coleta_fim": origem.coleta_fim, "cadastro_do_cnpj": origem.cadastro,
             "registros": registros[classe]} for classe, origem in sorted(tratados.origens.items())]


def gravar_manifesto(tratados: Tratados, pasta: Path, de_onde: dict, registros_de: dict[Path, int]) -> None:
    classes = {**tratados.nomes_das_classes, **{linha["classe"]: linha["nome_da_classe"] for linha in tratados.linhas if linha["nome_da_classe"]}}
    arquivos = []
    for caminho in sorted(p for p in (pasta / "dados").rglob("*") if p.is_file() and p.name != "manifesto.json"):
        relativo = caminho.relative_to(pasta).as_posix()
        arquivo = {"arquivo": relativo, "bytes": caminho.stat().st_size, "sha256": sha256(caminho)}
        if caminho in registros_de:
            arquivo["registros"] = registros_de[caminho]
        if caminho.suffix == ".parquet":
            classe = int(caminho.parent.name.removeprefix("classe-"))
            arquivo.update(classe=classe, nome_da_classe=classes[classe], ano=caminho.stem)
        arquivos.append(arquivo)
    gravar_json(pasta / "dados" / "manifesto.json", {
        **de_onde, **({"classes": _origem_das_classes(tratados, classes)} if tratados.anterior else {}),
        "registros": len(tratados.linhas),
        **({"ipca": {**resumo_do_ipca(tratados.linhas, tratados.ipca), "coletado_em": tratados.ipca.procedencia.get("coletado_em")}}
           if tratados.ipca else {}),
        **({"anp": resumo_da_anp(tratados.linhas, tratados.anp)} if tratados.anp else {}),
        "marcas_omitidas": sum(1 for linha in tratados.linhas if linha["marca_omitida"]),
        "colunas_do_parquet": [{"nome": campo.name, "tipo": str(campo.type)} for campo in ESQUEMA], "arquivos": arquivos})


# ---------- conciliação ----------

def _valor(preco, quantidade) -> Decimal | None:
    if preco is None or quantidade is None:
        return None
    return Decimal(str(preco)) * Decimal(str(quantidade))


def _somar(pares) -> dict[str, dict]:
    """Por PDM: registros, soma de preço vezes quantidade e quantos não têm um dos dois."""
    somas = defaultdict(lambda: {"registros": 0, "valor": Decimal(0), "sem_valor": 0})
    for pdm, preco, quantidade in pares:
        valor = _valor(preco, quantidade)
        somas[pdm]["registros"] += 1
        somas[pdm]["sem_valor"] += valor is None
        somas[pdm]["valor"] += valor or 0
    return somas


def _soma_da_origem(linhas: list[dict]) -> dict:
    return {"materiais": len(linhas), "registros": sum(linha["registros_gravados"] for linha in linhas),
            "valor": f'{sum((Decimal(linha["valor_gravado"]) for linha in linhas), Decimal(0)):f}'}


def conciliar(tratados: Tratados, pasta: Path) -> dict:
    """Compara, por PDM, os registros da fonte com os relidos do Parquet já gravado.

    O lado de entrada lê os campos originais, sem passar pela normalização, para que um erro dela
    apareça aqui. Da classe mantida, a entrada é o que a versão anterior declarou na conciliação dela. A soma é
    exata, em decimal.
    """
    registros, anterior = tratados.juncao["registros"], tratados.anterior
    mantidos = anterior.conciliacao if anterior else {}
    lidas = Counter(str(registro.get("codigoPdm")).strip() for lote in tratados.carga.lotes for registro in lote)
    antes = _somar((str(r.get("codigoPdm")).strip(), r.get("precoUnitario"), r.get("quantidade")) for r in registros.values())
    for pdm, declarado in mantidos.items():
        lidas[pdm] = declarado["registros_gravados"]
        antes[pdm] = {"registros": declarado["registros_gravados"], "valor": Decimal(declarado["valor_gravado"]),
                      "sem_valor": declarado["sem_preco_ou_quantidade"]}
    gravadas, chaves = [], []
    for caminho in sorted((pasta / "dados" / "parquet").rglob("*.parquet")):
        tabela = pq.ParquetFile(caminho).read(columns=["registro", "pdm", "preco", "quantidade"]).to_pydict()
        gravadas += zip(tabela["pdm"], tabela["preco"], tabela["quantidade"])
        chaves += tabela["registro"]
    depois = _somar(gravadas)
    por_pdm = []
    for pdm in sorted(set(antes) | set(depois), key=lambda valor: (len(valor), valor)):
        a, d = antes[pdm], depois[pdm]
        por_pdm.append({"pdm": pdm, **({"origem": DA_VERSAO_ANTERIOR if pdm in mantidos else DA_COLETA} if anterior else {}),
                        "linhas_lidas": lidas[pdm], "registros_de_entrada": a["registros"],
                        "registros_gravados": d["registros"], "valor_de_entrada": f'{a["valor"]:f}',
                        "valor_gravado": f'{d["valor"]:f}', "sem_preco_ou_quantidade": a["sem_valor"], "fechou": a == d})
    juncao = tratados.juncao
    sem_perda = juncao["linhas"] - juncao["repetidas"] - juncao["substituidas"] == len(registros)
    esperadas = [*registros, *(linha["registro"] for linha in anterior.linhas)] if anterior else [*registros]
    return {
        "fechou": sem_perda and sorted(chaves) == sorted(esperadas) and all(linha["fechou"] for linha in por_pdm),
        **({"origens": {origem: _soma_da_origem([linha for linha in por_pdm if linha["origem"] == origem])
                        for origem in (DA_COLETA, DA_VERSAO_ANTERIOR)}} if anterior else {}),
        "linhas_lidas": sum(lidas.values()), "repetidas": juncao["repetidas"], "versoes_antigas": juncao["substituidas"],
        "registros_de_entrada": len(esperadas), "registros_gravados": len(chaves),
        "valor_de_entrada": f'{sum((a["valor"] for a in antes.values()), Decimal(0)):f}',
        "valor_gravado": f'{sum((d["valor"] for d in depois.values()), Decimal(0)):f}', "por_pdm": por_pdm}


# ---------- varredura de dado pessoal ----------

class _TextoDoHtml(HTMLParser):
    """Textos e atributos de uma página, já sem o escape. Texto partido por marcação sai em pedaços e junto; o inteiro, uma vez.

    `small` conta como bloco porque nas tabelas ele ocupa outra linha. Emendado, "LTDA" e "CNPJ" viravam uma palavra só, e o nome da
    empresa deixava de ser reconhecido. As tabelas saem sem fechar célula nem linha: quem separa uma da outra é a abertura da
    seguinte, e a última acaba no fim de `thead` ou `tbody`.
    """

    BLOCOS = frozenset("p td th tr thead tbody li dt dd h1 h2 h3 h4 caption summary details section div table title desc text "
                       "label option body head main header footer nav small".split())

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.trechos, self._atual = [], []

    def _fechar_trecho(self):
        if len(self._atual) > 1:  # o de um pedaço só já entrou em `handle_data`
            self.trechos.append("".join(self._atual))
        self._atual = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCOS:
            self._fechar_trecho()
        self.trechos += [valor for _, valor in attrs if valor]

    def handle_endtag(self, tag):
        if tag in self.BLOCOS:
            self._fechar_trecho()

    def handle_data(self, dados):
        self.trechos.append(dados)
        self._atual.append(dados)

    def handle_comment(self, dados):
        self.trechos.append(dados)

    def close(self):
        super().close()
        self._fechar_trecho()


def _valores_do_json(valor):
    if isinstance(valor, dict):
        for chave, dentro in valor.items():
            yield chave
            if chave in ("sha256", "sha256_conteudo") and isinstance(dentro, str) and _SHA256.fullmatch(dentro):
                continue  # onze algarismos seguidos no meio de um resumo não são documento
            if chave in CAMPOS_DE_SOMA and isinstance(dentro, str) and _SOMA.fullmatch(dentro):
                continue
            yield from _valores_do_json(dentro)
    elif isinstance(valor, list):
        for dentro in valor:
            yield from _valores_do_json(dentro)
    elif isinstance(valor, (str, int)) and not isinstance(valor, bool):
        yield str(valor)


def _textos_do_html(texto: str) -> list[str]:
    leitor = _TextoDoHtml()
    leitor.feed(texto)
    leitor.close()
    return leitor.trechos


def _textos_do_xml(texto: str):
    """Textos e atributos de cada elemento, já sem o escape. O conteúdo em HTML de um feed é lido como página."""
    for elemento in ElementTree.fromstring(texto).iter():
        yield from elemento.attrib.values()
        yield from (parte for parte in (elemento.text, elemento.tail) if parte)
        if elemento.get("type") == "html" and elemento.text:
            yield from _textos_do_html(elemento.text)
    yield texto  # o que a leitura descarta, como um comentário


def _textos_do_csv(texto: str):
    """Células do CSV. Nas colunas numéricas decimais conhecidas, ignora só números decimais com vírgula."""
    leitor = csv.reader(io.StringIO(texto, newline=""), delimiter=";")
    cabecalho = next(leitor, None)
    if cabecalho is None:
        return
    yield from cabecalho
    decimais = {indice for indice, coluna in enumerate(cabecalho) if coluna in COLUNAS_DECIMAIS_DO_CSV}
    for linha in leitor:
        for indice, celula in enumerate(linha):
            if indice in decimais and _DECIMAL_BRASILEIRO.fullmatch(celula):
                continue
            yield celula


def textos_do_arquivo(caminho: Path):
    """Todos os textos de um arquivo gerado, valor a valor, como quem abre o arquivo leria."""
    if caminho.suffix == ".parquet":
        tabela = pq.ParquetFile(caminho).read()
        for coluna in tabela.column_names:
            if not pa.types.is_floating(tabela.schema.field(coluna).type):
                yield from (str(valor) for valor in tabela.column(coluna).unique().to_pylist() if valor is not None)
        return
    texto = caminho.read_text(encoding="utf-8-sig")
    if caminho.suffix == ".json":
        yield from _valores_do_json(json.loads(texto))
    elif caminho.suffix == ".csv":
        yield from _textos_do_csv(texto)
    elif caminho.suffix == ".html":
        yield from _textos_do_html(texto)
    elif caminho.suffix == ".xml":
        yield from _textos_do_xml(texto)
    else:
        yield texto


def varrer(pasta: Path, guarda: Guarda) -> int:
    """Confere todos os arquivos da pasta. Para no primeiro achado, sem dizer o que achou, só onde.

    A imagem no topo é a de `site.ESTATICOS`, que vem do repositório e é igual em toda geração. Em outra pasta ela não teria de onde vir:
    é lida como texto, e a geração para.
    """
    vistos, arquivos = set(), 0
    for caminho in sorted(p for p in pasta.rglob("*") if p.is_file()):
        arquivos += 1
        if caminho.suffix == ".png" and caminho.parent == pasta:
            continue
        for texto in textos_do_arquivo(caminho):
            if texto in vistos:
                continue
            achado = guarda.achado(texto)
            if achado:
                raise DadoPessoalNaSaida(f"{caminho.relative_to(pasta).as_posix()}: {achado} de fornecedor mascarado")
            vistos.add(texto)
    return arquivos


# ---------- tamanho ----------

def tamanho_por_formato(pasta: Path) -> dict[str, dict]:
    soma = defaultdict(lambda: {"arquivos": 0, "bytes": 0})
    for caminho in pasta.rglob("*"):
        if caminho.is_file():
            formato = soma[caminho.suffix.lstrip(".")]
            formato["arquivos"] += 1
            formato["bytes"] += caminho.stat().st_size
    return dict(sorted(soma.items()))


def conferir_tamanho(pasta: Path, teto: int = TETO_DO_SITE) -> int:
    """Tamanho do site em bytes. Acima do teto, a geração falha."""
    total = sum(formato["bytes"] for formato in tamanho_por_formato(pasta).values())
    if total > teto:
        raise SiteGrandeDemais(f"O site tem {total} bytes e o teto é {teto}")
    return total
