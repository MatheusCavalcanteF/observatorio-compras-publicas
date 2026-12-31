"""O acervo entre uma versão e outra: o que o Parquet público não traz, e a junção com uma coleta nova.

A primeira versão publica classe por classe. A coleta bruta não sai da máquina que coletou, então a rodada
seguinte refaz as classes anteriores a partir dos anexos da versão, que já estão mascarados. O Parquet público
não basta para isso, e a versão leva mais dois anexos:

- `acervo-complemento.parquet`: por registro, os nomes que as páginas e o CSV mostram (unidade compradora,
  município, item, material e classe), a capacidade da embalagem, se a marca foi omitida e a ressalva do nome;
- `acervo-classes.json`: por classe, a coleta, o mês do cadastro e os totais que a fonte informou; por código e
  unidade, quantos fornecedores distintos há em cada classe sem nome; e se a versão foi feita com pedidos de retirada.

O histórico de novidades vai no arquivo que o site já publica, `novidades.json` (`novidades.py`). Uma versão antiga pode não o ter.

Tudo isso já é público no site. Quem ficou sem nome não tem identificador em lugar nenhum, nem um número no
lugar dele: um número igual em duas linhas diria que elas são da mesma pessoa. Por isso a contagem de distintos
vai pronta, por grupo, e não é refeita a partir das linhas. Também por isso não há total de distintos sem nome
do acervo inteiro: a mesma pessoa pode estar em duas classes, e não dá para saber.

Uma classe vem inteira de uma coleta só. A classe pedida na coleta nova substitui a anterior, mesmo que tenha
voltado vazia; as outras são mantidas. Se a coleta traz só uma parte de uma classe mantida, por PDM, por código ou
porque a fonte mudou um material de classe, a junção para e diz qual classe coletar inteira.

Quem tem nome numa classe mantida é conferido de novo com o cadastro da rodada e perde o nome se ele não o exibe mais,
se a coleta nova o mascara ou se houve pedido de retirada (`fornecedores.reclassificar` e `mascarar_mantidas`). O
contrário não acontece: quem estava sem nome fica sem nome até a classe ser coletada de novo, porque a versão não tem
o identificador dele. O mês do cadastro da classe mantida passa a ser o da rodada, que é o que responde por quem ainda
tem nome nela. A razão social mostrada não muda: é a daquela coleta. Numa rodada sem cadastro nada é conferido de
novo, e o mês da classe continua o que era.

Se a versão anterior foi feita com pedidos de retirada, a rodada precisa do arquivo deles (`retiradas.py`). Sem ele, a
classe coletada de novo traria os nomes de volta.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from investigacao import privacidade as p
from observatorio import exportar, novidades, precos
from observatorio.fornecedores import CadastroDoMes, basicos_com_nome, mascarar_mantidas, reclassificar
from observatorio.retiradas import Retiradas, RetiradasInvalidas, conferir as conferir_historico

VERSAO = 1
COMPLEMENTO = "acervo-complemento.parquet"
CLASSES = "acervo-classes.json"

ESQUEMA = pa.schema([
    ("registro", pa.int64()), ("nome_da_unidade_compradora", pa.string()), ("nome_do_municipio", pa.string()),
    ("descricao", pa.string()), ("nome_do_pdm", pa.string()), ("nome_da_classe", pa.string()), ("capacidade", pa.float64()),
    ("marca_omitida", pa.bool_()), ("fornecedor_ressalva", pa.string())])

_HORA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_MES = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_CODIGO = re.compile(r"0|[1-9][0-9]{0,17}")


class ReleaseInvalido(RuntimeError):
    """Os arquivos não são os que o manifesto e o índice descrevem."""


class AcumuloInvalido(RuntimeError):
    """A coleta nova não pode ser juntada à versão anterior como está."""


def _natural(valor) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool) and valor >= 0


# ---------- gravação ----------

def _distintos(tratados: exportar.Tratados) -> dict[tuple[int, str], dict[str, int]]:
    """Fornecedores distintos sem nome de cada código e unidade, só com os preços que a lista de quem fornece conta."""
    grupos = precos.por_grupo([linha for linha in tratados.linhas if precos.comparavel(linha)])
    contagem = {grupo: dict(tratados.fornecedores.distintos_sem_nome(linhas)) for grupo, linhas in grupos.items()}
    return {grupo: classes for grupo, classes in contagem.items() if classes}


def gravar(tratados: exportar.Tratados, pasta: Path) -> None:
    """Os dois anexos, a partir do que gerou o site."""
    linhas = [{coluna: linha[coluna] for coluna in ESQUEMA.names} for linha in tratados.linhas]
    pq.write_table(pa.Table.from_pylist(linhas, schema=ESQUEMA), pasta / COMPLEMENTO, compression="zstd", compression_level=9)
    pdms, codigos = defaultdict(set), defaultdict(set)
    for linha in tratados.linhas:
        pdms[linha["classe"]].add(linha["pdm"])
        codigos[linha["classe"]].add(linha["codigo"])
    classes = [{
        "classe": classe, "fonte": origem.fonte, "coleta_inicio": origem.coleta_inicio, "coleta_fim": origem.coleta_fim,
        "cadastro_do_cnpj": origem.cadastro,
        "totais_por_pdm": {pdm: origem.totais_por_pdm[pdm] for pdm in sorted(pdms[classe]) if pdm in origem.totais_por_pdm},
        "totais_por_codigo": {str(codigo): origem.totais_por_codigo[codigo] for codigo in sorted(codigos[classe])
                              if codigo in origem.totais_por_codigo}}
        for classe, origem in sorted(tratados.origens.items())]
    sem_nome = [{"codigo": codigo, "unidade": unidade, "classe": classe, "fornecedores": quantos}
                for (codigo, unidade), contagem in sorted(_distintos(tratados).items()) for classe, quantos in sorted(contagem.items())]
    com_retiradas = tratados.retiradas.pedidos > 0 or (tratados.anterior is not None and tratados.anterior.com_retiradas)
    exportar.gravar_json(pasta / CLASSES, {"versao": VERSAO, "retiradas": com_retiradas, "classes": classes,
                                           "fornecedores_sem_nome": sem_nome})


# ---------- leitura e conferência ----------

def ler_tabela(caminho: Path, esquema: pa.Schema) -> pa.Table:
    """O Parquet inteiro, se tiver as colunas do esquema e nenhum metadado além do esquema."""
    try:
        arquivo = pq.ParquetFile(caminho)
        tabela, metadados = arquivo.read(), set(arquivo.metadata.metadata or {})
        arquivo.close()
    except (pa.ArrowException, OSError):
        raise ReleaseInvalido(f"{caminho.name}: não é um Parquet que dê para ler") from None
    if tabela.schema.remove_metadata() != esquema or metadados - {b"ARROW:schema"}:
        raise ReleaseInvalido(f"{caminho.name}: as colunas não são as do esquema")
    return tabela


def _totais(conteudo) -> bool:
    return isinstance(conteudo, dict) and all(_CODIGO.fullmatch(codigo) and _natural(total) for codigo, total in conteudo.items())


def _ler_classes(conteudo: dict) -> tuple[dict[int, exportar.Origem], dict[tuple[int, str], dict[str, int]]]:
    """As origens por classe e os distintos sem nome por grupo, com a forma de cada campo conferida."""
    origens, distintos = {}, defaultdict(dict)
    try:
        if type(conteudo["versao"]) is not int or conteudo["versao"] != VERSAO or not isinstance(conteudo["retiradas"], bool):
            raise ValueError
        for item in conteudo["classes"]:
            certo = (_natural(item["classe"]) and item["classe"] not in origens and isinstance(item["fonte"], str)
                     and _HORA.fullmatch(item["coleta_inicio"]) and _HORA.fullmatch(item["coleta_fim"])
                     and (item["cadastro_do_cnpj"] is None or _MES.fullmatch(item["cadastro_do_cnpj"]))
                     and _totais(item["totais_por_pdm"]) and _totais(item["totais_por_codigo"]))
            if not certo:
                raise ValueError
            origens[item["classe"]] = exportar.Origem(
                item["fonte"], item["coleta_inicio"], item["coleta_fim"], item["cadastro_do_cnpj"], item["totais_por_pdm"],
                {int(codigo): total for codigo, total in item["totais_por_codigo"].items()})
        for item in conteudo["fornecedores_sem_nome"]:
            grupo, classe = (item["codigo"], item["unidade"]), item["classe"]
            if set(item) != {"codigo", "unidade", "classe", "fornecedores"} or classe in distintos[grupo]:
                raise ValueError
            distintos[grupo][classe] = item["fornecedores"]
    except (KeyError, TypeError, ValueError):
        raise ReleaseInvalido(f"{CLASSES}: não tem o formato esperado") from None
    return origens, dict(distintos)


def conferir(linhas: list[dict], complemento: pa.Table, classes: dict) -> None:
    """Os dois anexos descrevem exatamente as linhas dos Parquet públicos, dadas em `linhas`.

    A contagem de distintos não dá para refazer, mas dá para limitar: existe para os mesmos grupos e classes que têm
    preço sem nome, e vai de um até o número de preços.
    """
    por_registro = {linha["registro"]: linha for linha in linhas}
    extras = complemento.select(["registro", "capacidade", "marca_omitida", "fornecedor_ressalva"]).to_pylist()
    if len(extras) != len(linhas) or {extra["registro"] for extra in extras} != set(por_registro):
        raise ReleaseInvalido(f"{COMPLEMENTO}: os registros não são os dos Parquet")
    for extra in extras:
        linha = por_registro[extra["registro"]]
        if not isinstance(extra["marca_omitida"], bool) or (extra["marca_omitida"] and linha["marca"] is not None) \
                or extra["fornecedor_ressalva"] not in ((None, p.RESSALVA_SEM_NOME_NO_CADASTRO)
                                                        if linha["fornecedor_classe"] == p.PESSOA_JURIDICA else (None,)):
            raise ReleaseInvalido(f"{COMPLEMENTO}: há marca omitida ou ressalva que não combina com o registro")

    origens, distintos = _ler_classes(classes)
    if set(origens) != {linha["classe"] for linha in linhas}:
        raise ReleaseInvalido(f"{CLASSES}: as classes não são as dos Parquet")
    if any(linha["fornecedor_classe"] == p.PESSOA_JURIDICA and origens[linha["classe"]].cadastro is None for linha in linhas):
        raise ReleaseInvalido(f"{CLASSES}: há fornecedor com nome numa classe sem o cadastro do CNPJ")
    capacidade_de = {extra["registro"]: extra["capacidade"] for extra in extras}  # o Parquet público não a traz
    precos_sem_nome = Counter((linha["codigo"], linha["unidade"], linha["fornecedor_classe"]) for linha in linhas
                              if linha["fornecedor_classe"] != p.PESSOA_JURIDICA
                              and precos.comparavel({**linha, "capacidade": capacidade_de[linha["registro"]]}))
    contados = {(*grupo, classe): quantos for grupo, contagem in distintos.items() for classe, quantos in contagem.items()}
    if set(contados) != set(precos_sem_nome) \
            or not all(_natural(quantos) and 1 <= quantos <= precos_sem_nome[chave] for chave, quantos in contados.items()):
        raise ReleaseInvalido(f"{CLASSES}: a contagem de fornecedores sem nome não combina com os Parquet")


def ler(pasta: Path, parquets: list[str], classes: dict, conciliacao: dict, sha256: str) -> exportar.Anterior:
    """A versão inteira, na forma que a geração usa. Quem chama já a conferiu com `coletar.verificar_release`."""
    extras = {extra["registro"]: extra for extra in ler_tabela(pasta / COMPLEMENTO, ESQUEMA).to_pylist()}
    linhas = [{**linha, **extras[linha["registro"]], "data": linha["data"].isoformat() if linha["data"] else None}
              for nome in parquets for linha in ler_tabela(pasta / nome, exportar.ESQUEMA).to_pylist()]
    linhas.sort(key=precos.ordem)
    precos.marcar(linhas)
    origens, distintos = _ler_classes(classes)
    return exportar.Anterior(sha256, linhas, origens, distintos, {linha["pdm"]: linha for linha in conciliacao["por_pdm"]},
                             classes["retiradas"], antes=novidades.resumir(linhas))


# ---------- junção ----------

def conferir_retiradas(anterior: exportar.Anterior | None, retiradas: Retiradas) -> None:
    """A lista precisa incluir todas as retiradas, inclusive numa geração sem versão anterior."""
    try:
        conferir_historico(retiradas, obrigatorio=bool(anterior and anterior.com_retiradas))
    except RetiradasInvalidas as erro:
        raise AcumuloInvalido(str(erro)) from None


def _mantidas(anterior: exportar.Anterior, pedidas: frozenset[int]) -> list[dict]:
    return [linha for linha in anterior.linhas if linha["classe"] not in pedidas]


def basicos_mantidos(anterior: exportar.Anterior, pedidas: frozenset[int]) -> frozenset[str]:
    """CNPJs básicos com nome nas classes que a coleta não pediu. O cadastro da rodada precisa cobrir todos."""
    return basicos_com_nome(_mantidas(anterior, pedidas))


def conferir_sobra(anterior: exportar.Anterior, pedidas: frozenset[int], ha_novos: bool) -> None:
    """A coleta vazia tira a classe pedida, mas não pode deixar o acervo sem nenhum registro."""
    if not ha_novos and not _mantidas(anterior, pedidas):
        raise AcumuloInvalido("A coleta não trouxe nenhum registro, e a versão anterior não tem outra classe para manter: o acervo "
                              "ficaria vazio")


def _conferir_separacao(mantidas: list[dict], outras: list[dict], novas: set[int]) -> None:
    """Classe mantida não pode ter registro, PDM nem código em comum com o que é novo ou foi substituído."""
    em_conflito = {linha["classe"] for linha in mantidas} & novas
    for campo in ("registro", "pdm", "codigo"):
        de_fora = {linha[campo] for linha in outras}
        em_conflito |= {linha["classe"] for linha in mantidas if linha[campo] in de_fora}
    if em_conflito:
        raise AcumuloInvalido(
            f"A coleta nova tem só uma parte de classe que a versão anterior já traz: {', '.join(map(str, sorted(em_conflito)))}. "
            "Uma classe vem inteira de uma coleta só; colete também essa(s) com --classe")


def acumular(tratados: exportar.Tratados, anterior: exportar.Anterior, cadastro: CadastroDoMes) -> exportar.Tratados:
    """A coleta nova mais as classes que ela não pediu, mantidas da versão anterior e conferidas com o cadastro da rodada."""
    pedidas = tratados.carga.classes
    conferir_sobra(anterior, pedidas, bool(tratados.linhas))
    mantidas = [dict(linha) for linha in _mantidas(anterior, pedidas)]
    trocadas = [linha for linha in anterior.linhas if linha["classe"] in pedidas]
    _conferir_separacao(mantidas, tratados.linhas + trocadas, {linha["classe"] for linha in tratados.linhas})

    pdms, grupos = {linha["pdm"] for linha in mantidas}, set(precos.por_grupo(mantidas))
    fornecedores, perderam = mascarar_mantidas(
        mantidas, {grupo: classes for grupo, classes in anterior.distintos.items() if grupo in grupos}, tratados.linhas,
        tratados.fornecedores, precos.comparavel, reclassificar(mantidas, cadastro) if cadastro.mes else {},
        tratados.retiradas.registros)
    origens = {classe: replace(origem, cadastro=max(origem.cadastro, cadastro.mes)) if origem.cadastro and cadastro.mes else origem
               for classe, origem in anterior.origens.items() if classe not in pedidas}
    ficam = replace(anterior, linhas=mantidas, origens=origens, distintos=fornecedores.distintos_mantidos,
                    conciliacao={pdm: linha for pdm, linha in anterior.conciliacao.items() if pdm in pdms},
                    substituidas=frozenset(anterior.origens) & pedidas, perderam_o_nome=perderam)
    return replace(tratados, linhas=sorted(tratados.linhas + mantidas, key=precos.ordem), fornecedores=fornecedores,
                   origens={**tratados.origens, **origens}, anterior=ficam)
