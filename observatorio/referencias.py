"""Preços de referência oficiais: combustíveis, da ANP, e medicamentos, da CMED. Só biblioteca padrão.

Lê os arquivos que as duas fontes publicam, já baixados, e compara um preço de compra com eles. Nenhuma página do site usa isto ainda. A
medição 20 mostra de onde vêm os arquivos e o que dá para comparar.

ANP: levantamento de preços de combustíveis
-------------------------------------------
Um CSV, solto ou dentro de um zip, com um preço por posto, produto e dia de coleta. É preço de bomba: o que o consumidor paga no varejo.
`agregar_anp` resume por mês, UF e produto. O arquivo traz nome, CNPJ e endereço do posto; daqui só sai um número de ordem, usado
para contar postos.

`coletas` e `postos` são contas diferentes: o mesmo posto é visitado mais de uma vez no mês. Um resumo com menos de MINIMO_DE_POSTOS não
vira referência.

CMED: preços máximos de medicamentos
------------------------------------
Um XLSX com uma linha por apresentação e duas famílias de colunas, uma por alíquota de ICMS: Preço Fábrica (PF) e Preço Máximo de Venda ao
Governo (PMVG). A coluna PMVG vem preenchida em todas as linhas, mas só vale para o medicamento com "Sim" em CAP. Nos outros, diz
o cabeçalho da própria lista, o limite nas vendas ao governo é o PF. `limite_para_o_governo` aplica essa regra. Medicamento de regime
"Liberado" não tem limite.

A alíquota é a do estado de destino, e a lista não diz qual é a de cada um: quem compara tem de informar.

O preço é o da embalagem inteira. `unidades_na_embalagem` só responde quando a apresentação não deixa dúvida: comprimido, cápsula ou drágea,
sem outro número no meio e sem kit.

A lista identifica a apresentação por código GGREM, registro e EAN, que o Compras.gov.br não informa. Princípio ativo igual não basta: a
concentração, a forma e a quantidade mudam o preço. Por isso não há busca por nome.

Comparação
----------
`comparar_com_referencia` devolve a razão entre o preço da compra e a referência, só com a mesma unidade física, uma data dentro da
vigência e a mesma UF ou alíquota. Fora disso não há razão, e o motivo sai escrito. A ressalva vai sempre junto. A função não classifica o
preço nem a compra.
"""
from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import zipfile
from array import array
from calendar import monthrange
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import NamedTuple
from xml.etree import ElementTree

from investigacao import estatistica
from investigacao.coleta import Coletor
from investigacao.comum import em_pasta_versionada
from investigacao.texto import sem_acentos

LIMITE_ABERTO = 1_000_000_000  # bytes de um arquivo já descompactado: o maior das duas fontes tem 73 milhões
MINIMO_DE_POSTOS = 5  # com menos, mediana e quartis são quase o preço de um posto

LITRO, METRO_CUBICO, BOTIJAO = "litro", "m³", "botijão de 13 kg"
COMPRIMIDO, CAPSULA, DRAGEA, EMBALAGEM = "comprimido", "cápsula", "drágea", "embalagem"


class ReferenciaInvalida(ValueError):
    """O arquivo não segue o contrato. A mensagem diz a linha e o campo, nunca o conteúdo: o da ANP traz nome e endereço de posto."""


def _recusar(motivo: str):
    raise ReferenciaInvalida(motivo) from None


_NUMERO = re.compile(r"(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+)(?:,[0-9]+)?")


def _preco(texto: str, onde: str) -> float:
    """Número com vírgula decimal, maior que zero. "6", "6,5" e "1.234,56" valem; "6.49" não, porque o ponto é de milhar."""
    texto = texto.strip()
    valor = float(texto.replace(".", "").replace(",", ".")) if _NUMERO.fullmatch(texto) else 0.0
    if not 0 < valor < math.inf:
        _recusar(f"{onde}: o preço não é um número maior que zero")
    return valor


# ---------- download ----------

def conferir_destino(caminho: Path) -> Path:
    """Arquivo da fonte não vai para o Git, e não se grava por cima do que já foi baixado."""
    caminho = Path(caminho).resolve()
    if em_pasta_versionada(caminho):
        raise ValueError("O arquivo da fonte precisa ficar em dados/ ou fora de qualquer repositório")
    if caminho.exists():
        raise ValueError("Já existe um arquivo com esse nome")
    return caminho


def baixar(coletor: Coletor, url: str, destino: Path) -> dict:
    """Baixa em fluxo e devolve a procedência. O nome final só aparece com o arquivo inteiro."""
    destino = conferir_destino(destino)
    with coletor.fluxo(url) as resposta:
        if resposta.status != 200:
            _recusar(f"A fonte respondeu {resposta.status}")
        destino.parent.mkdir(parents=True, exist_ok=True)
        parcial, resumo = destino.with_name(destino.name + ".parcial"), hashlib.sha256()
        try:
            with parcial.open("wb") as saida:
                for bloco in resposta.blocos:
                    saida.write(bloco)
                    resumo.update(bloco)
            esperado = resposta.cabecalho("content-length")
            if not resposta.bytes_lidos or (esperado is not None and int(esperado) != resposta.bytes_lidos):
                _recusar("O arquivo chegou vazio ou incompleto")
            parcial.replace(destino)
        finally:
            parcial.unlink(missing_ok=True)
        return {"url": url, "bytes": resposta.bytes_lidos, "sha256": resumo.hexdigest(), "coletado_em": resposta.coletado_em,
                "tipo": resposta.cabecalho("content-type")}


# ---------- ANP ----------

CABECALHO_DA_ANP = ("Regiao - Sigla", "Estado - Sigla", "Municipio", "Revenda", "CNPJ da Revenda", "Nome da Rua", "Numero Rua", "Complemento",
                    "Bairro", "Cep", "Produto", "Data da Coleta", "Valor de Venda", "Valor de Compra", "Unidade de Medida", "Bandeira")
UFS = frozenset("AC AL AM AP BA CE DF ES GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO".split())
UNIDADE_DO_PRODUTO = {"GASOLINA": LITRO, "GASOLINA ADITIVADA": LITRO, "ETANOL": LITRO, "DIESEL": LITRO, "DIESEL S10": LITRO, "GNV": METRO_CUBICO,
                      "GLP": BOTIJAO}
UNIDADES_DA_ANP = {"R$ / litro": LITRO, "R$ / m³": METRO_CUBICO, "R$ / m3": METRO_CUBICO, "R$ / 13 kg": BOTIJAO}

# Códigos do catálogo do Compras.gov.br cuja descrição é a do produto que a ANP pesquisa. Ficam de fora, de propósito: diesel sem teor de
# enxofre (461552) ou com 50 mg/kg (461549), gasolina aditivada de octanagem 91 e 95 (461507 e 461508), de aviação e diesel marítimo. O código do
# GLP doméstico serve ao botijão de 13 e ao de 45 kg: quem separa é a unidade.
PRODUTO_DO_CODIGO = {461506: "GASOLINA", 461548: "DIESEL S10", 477915: "DIESEL", 461652: "GLP"}

_DATA = re.compile(r"([0-9]{2})/([0-9]{2})/([0-9]{4})")


class Coleta(NamedTuple):
    """Um preço de bomba. `posto` é um número de ordem que só vale para a leitura que o criou."""
    produto: str
    uf: str
    municipio: str
    dia: date
    preco: float
    unidade: str
    posto: int


class ResumoDaAnp(NamedTuple):
    mes: str
    uf: str
    produto: str
    unidade: str
    mediana: float
    q1: float
    q3: float
    minimo: float
    maximo: float
    coletas: int
    postos: int


def _dia(texto: str, onde: str) -> date:
    achado = _DATA.fullmatch(texto.strip())
    try:
        return date(int(achado[3]), int(achado[2]), int(achado[1]))
    except (TypeError, ValueError):
        _recusar(f"{onde}: a data não é um dia no formato DD/MM/AAAA")


@contextmanager
def _csv_da_anp(caminho: Path) -> Iterator[Iterator[list[str]]]:
    try:
        if zipfile.is_zipfile(caminho):
            with zipfile.ZipFile(caminho) as pacote:
                membros = [membro for membro in pacote.infolist() if not membro.is_dir()]
                if len(membros) != 1 or not membros[0].filename.lower().endswith(".csv") or membros[0].file_size > LIMITE_ABERTO:
                    _recusar("O zip da ANP não tem um CSV só, de tamanho razoável")
                with pacote.open(membros[0]) as bruto, io.TextIOWrapper(bruto, encoding="utf-8-sig", newline="") as texto:
                    yield csv.reader(texto, delimiter=";", strict=True)
        else:
            with Path(caminho).open(encoding="utf-8-sig", newline="") as texto:
                yield csv.reader(texto, delimiter=";", strict=True)
    except OSError:
        _recusar("O arquivo da ANP não pôde ser lido")
    except (UnicodeDecodeError, csv.Error, zipfile.BadZipFile):
        _recusar("O arquivo da ANP não é um CSV em UTF-8")


def ler_anp(caminhos: Iterable[Path]) -> Iterator[Coleta]:
    """As coletas de um ou mais arquivos. O mesmo mês de um produto em dois arquivos para a leitura: as coletas contariam em dobro."""
    postos: dict[str, int] = {}
    ja_lidos: set[tuple[str, int, int]] = set()
    for caminho in caminhos:
        deste, vistas = set(), set()
        with _csv_da_anp(caminho) as linhas:
            if tuple(next(linhas, ())) != CABECALHO_DA_ANP:
                _recusar("O cabeçalho do arquivo da ANP não é o esperado")
            for campos in linhas:
                onde = f"linha {linhas.line_num}"
                if len(campos) != len(CABECALHO_DA_ANP):
                    _recusar(f"{onde}: número de colunas diferente do cabeçalho")
                linha = dict(zip(CABECALHO_DA_ANP, campos))
                produto, uf, unidade = linha["Produto"], linha["Estado - Sigla"], UNIDADES_DA_ANP.get(linha["Unidade de Medida"])
                if produto not in UNIDADE_DO_PRODUTO or uf not in UFS:
                    _recusar(f"{onde}: produto ou UF fora do contrato")
                if unidade != UNIDADE_DO_PRODUTO[produto]:
                    _recusar(f"{onde}: a unidade não é a do produto")
                cnpj = re.sub(r"[ ./-]", "", linha["CNPJ da Revenda"])
                if not re.fullmatch(r"[0-9A-Z]{12}[0-9]{2}", cnpj):
                    _recusar(f"{onde}: o identificador do posto não tem o formato de CNPJ")
                dia, posto = _dia(linha["Data da Coleta"], onde), postos.setdefault(cnpj, len(postos))
                if (produto, dia.year, dia.month) in ja_lidos:
                    _recusar(f"{onde}: outro arquivo já trouxe esse produto nesse mês")
                if (posto, produto, dia) in vistas:
                    _recusar(f"{onde}: o mesmo posto, produto e dia já apareceu no arquivo")
                vistas.add((posto, produto, dia))
                deste.add((produto, dia.year, dia.month))
                yield Coleta(produto, uf, linha["Municipio"].strip(), dia, _preco(linha["Valor de Venda"], onde), unidade, posto)
        ja_lidos |= deste


def agregar_anp(coletas: Iterable[Coleta]) -> dict[tuple[str, str, str], ResumoDaAnp]:
    """Resumo por (mês, UF, produto). Cada coleta pesa igual: não é a média que a ANP publica, que é ponderada."""
    precos: dict[tuple[str, str, str], array] = {}
    postos: dict[tuple[str, str, str], set[int]] = {}
    for coleta in coletas:
        chave = (f"{coleta.dia:%Y-%m}", coleta.uf, coleta.produto)
        precos.setdefault(chave, array("d")).append(coleta.preco)
        postos.setdefault(chave, set()).add(coleta.posto)
    resumos = {}
    for chave in sorted(precos):
        ordenados = sorted(precos[chave])
        q1, mediana, q3 = (round(estatistica.quantil(ordenados, fracao), 4) for fracao in (0.25, 0.5, 0.75))
        resumos[chave] = ResumoDaAnp(*chave, UNIDADE_DO_PRODUTO[chave[2]], mediana, q1, q3, ordenados[0], ordenados[-1], len(ordenados),
                                     len(postos[chave]))
    return resumos


# ---------- planilha XLSX, sem dependência ----------

_FOLHA = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_RELACAO = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PACOTE = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CELULA = re.compile(r"([A-Z]{1,3})[0-9]+")
_ASSINATURA_DO_XLS = bytes((0xD0, 0xCF, 0x11, 0xE0))


def _conferir_xml(pacote: zipfile.ZipFile, nome: str) -> None:
    """Declaração de tipo num XML permite entidade que cresce sem fim ou lê arquivo local. Planilha não precisa disso."""
    resto = b""
    with pacote.open(nome) as bruto:
        while bloco := bruto.read(1 << 20):
            trecho = resto + bloco
            if b"<!DOCTYPE" in trecho or b"\x00" in trecho:
                _recusar("A planilha tem um XML com declaração de tipo ou em codificação inesperada")
            resto = trecho[-16:]


def _elementos(pacote: zipfile.ZipFile, nome: str, marca: str) -> Iterator[ElementTree.Element]:
    """Os elementos com a marca, um por vez, sem guardar os que já passaram."""
    _conferir_xml(pacote, nome)
    with pacote.open(nome) as bruto:
        raiz = None
        for evento, elemento in ElementTree.iterparse(bruto, events=("start", "end")):
            if raiz is None:
                raiz = elemento
            if evento == "end" and elemento.tag == marca:
                yield elemento
                raiz.clear()


def _texto(elemento: ElementTree.Element) -> str:
    """Texto de uma célula, inteiro ou em pedaços formatados. A leitura fonética, que alguns editores guardam ao lado, não entra."""
    pedacos = [filho if filho.tag == _FOLHA + "t" else filho.find(_FOLHA + "t") for filho in elemento if filho.tag in (_FOLHA + "t", _FOLHA + "r")]
    return "".join(pedaco.text or "" for pedaco in pedacos if pedaco is not None)


class Planilha:
    """Leitura mínima de um XLSX: o texto de cada célula preenchida, linha a linha."""

    def __init__(self, pacote: zipfile.ZipFile):
        self._pacote, nomes = pacote, set(pacote.namelist())
        if sum(membro.file_size for membro in pacote.infolist()) > LIMITE_ABERTO or "xl/workbook.xml" not in nomes:
            _recusar("O arquivo não é uma planilha XLSX de tamanho razoável")
        relacoes = _elementos(pacote, "xl/_rels/workbook.xml.rels", _PACOTE + "Relationship")
        destinos = {relacao.get("Id"): relacao.get("Target", "") for relacao in relacoes}
        self.folhas = {}
        for folha in _elementos(pacote, "xl/workbook.xml", _FOLHA + "sheet"):
            destino = destinos.get(folha.get(_RELACAO + "id"), "")
            self.folhas[folha.get("name")] = destino.removeprefix("/") if destino.startswith("/") else f"xl/{destino}"
        comuns = _elementos(pacote, "xl/sharedStrings.xml", _FOLHA + "si") if "xl/sharedStrings.xml" in nomes else ()
        self._textos = [_texto(texto) for texto in comuns]

    def linhas(self, folha: str) -> Iterator[tuple[int, dict[str, str]]]:
        """Número da linha e o texto por letra de coluna. Número vem como está no arquivo, com ponto decimal."""
        if folha not in self.folhas:
            _recusar("A planilha não tem a aba esperada")
        for posicao, linha in enumerate(_elementos(self._pacote, self.folhas[folha], _FOLHA + "row"), 1):
            celulas = {}
            for celula in linha.iter(_FOLHA + "c"):
                coluna, valor = _CELULA.fullmatch(celula.get("r") or ""), celula.find(_FOLHA + "v")
                if coluna is None:
                    _recusar("A planilha tem uma célula sem posição")
                if celula.get("t") == "inlineStr":
                    celulas[coluna[1]] = _texto(celula.find(_FOLHA + "is"))
                elif valor is not None and valor.text is not None:
                    celulas[coluna[1]] = self._textos[int(valor.text)] if celula.get("t") == "s" else valor.text
            yield int(linha.get("r") or posicao), celulas


@contextmanager
def abrir_planilha(caminho: Path) -> Iterator[Planilha]:
    try:
        with Path(caminho).open("rb") as bruto:
            if bruto.read(4) == _ASSINATURA_DO_XLS:
                _recusar("O arquivo é um .xls antigo, em formato binário, que não é lido aqui: use a edição em .xlsx")
        with zipfile.ZipFile(caminho) as pacote:
            yield Planilha(pacote)
    except OSError:
        _recusar("A planilha não pôde ser lida")
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, IndexError, AttributeError, UnicodeDecodeError):
        _recusar("O arquivo não é uma planilha XLSX válida")


# ---------- CMED ----------

ABA_DO_CABECALHO, ABA_DA_LISTA = "Cabeçalho", "Lista PMVG"
SEM_IMPOSTOS = "sem impostos"
ALIQUOTAS = (SEM_IMPOSTOS, "0%", *(f"{taxa}%{area}" for taxa in ("12", "17", "17,5", "18", "19", "19,5", "20", "20,5", "21", "22", "22,5", "23")
                                   for area in ("", " ALC")))  # ALC: área de livre comércio
COLUNAS_DA_CMED = ("SUBSTÂNCIA", "CÓDIGO GGREM", "REGISTRO", "EAN 1", "EAN 2", "EAN 3", "PRODUTO", "APRESENTAÇÃO",
                   "TIPO DE PRODUTO (STATUS DO PRODUTO)", "REGIME DE PREÇO", "RESTRIÇÃO HOSPITALAR", "CAP", "CONFAZ 87", "ICMS 0%",
                   "ANÁLISE RECURSAL")
REGULADO, LIBERADO = "Regulado", "Liberado"
_PUBLICADA = re.compile(r"Publicada em ([0-9]{2}/[0-9]{2}/[0-9]{4})\b")
_SIM_OU_NAO = {"Sim": True, "Não": False}
# Uma forma sólida só, sem outra quantidade antes: "50 MG + 12,5 MG COM ... X 30" é uma associação; "... X 7 + 180 MG COM ... X 21", um kit.
_SOLIDO = re.compile(r"(?:(?!\b(?:COM|CAP|DRG|X)\b).)*\b(COM|CAP|DRG)\b([^0-9+]*) X ([0-9]{1,4})(?: \(EMB (?:HOSP|FRAC|MULT)\))?")
_UNIDADE_DO_SOLIDO = {"COM": COMPRIMIDO, "CAP": CAPSULA, "DRG": DRAGEA}


@dataclass(frozen=True, slots=True)
class Apresentacao:
    """Um medicamento numa embalagem. `pf` e `pmvg` seguem a ordem de ALIQUOTAS."""
    substancias: tuple[str, ...]
    produto: str
    apresentacao: str
    ggrem: str
    registro: str | None
    eans: tuple[str, ...]
    tipo: str | None
    regime: str
    restricao_hospitalar: bool
    cap: bool
    confaz_87: bool
    icms_zero: bool
    analise_recursal: str | None
    pf: tuple[float, ...] = field(repr=False)
    pmvg: tuple[float, ...] = field(repr=False)


@dataclass(frozen=True)
class ListaDaCmed:
    publicada_em: date
    apresentacoes: tuple[Apresentacao, ...] = field(repr=False)

    def por_ggrem(self, codigo: str) -> Apresentacao | None:
        return next((item for item in self.apresentacoes if item.ggrem == codigo), None)

    def por_ean(self, ean: str) -> tuple[Apresentacao, ...]:
        """Pode haver mais de uma: a lista repete EAN em apresentações diferentes."""
        return tuple(item for item in self.apresentacoes if ean in item.eans)


def _titulo(texto: str) -> str:
    """O nome de uma coluna sem os espaços que mudam de uma para outra: "PF 0%" e "PMVG 0 %", "PF 12 %  ALC"."""
    return re.sub(r" %", "%", " ".join(texto.split()))


def _coluna_do_preco(familia: str, aliquota: str) -> str:
    return f'{familia} {"Sem Impostos" if aliquota == SEM_IMPOSTOS else aliquota}'


def _colunas(cabecalho: dict[str, str]) -> dict[str, str]:
    """Letra de cada coluna usada. Alíquota nova ou que sumiu para a leitura: alguém precisa saber que a tabela mudou."""
    letras: dict[str, str] = {}
    for letra, texto in cabecalho.items():
        if _titulo(texto) in letras:
            _recusar("A lista da CMED tem uma coluna repetida")
        letras[_titulo(texto)] = letra
    precos = {_coluna_do_preco(familia, aliquota) for familia in ("PF", "PMVG") for aliquota in ALIQUOTAS}
    if not set(COLUNAS_DA_CMED) <= set(letras) or {nome for nome in letras if nome.startswith(("PF ", "PMVG "))} != precos:
        _recusar("As colunas da lista da CMED não são as esperadas")
    return {nome: letras[nome] for nome in (*COLUNAS_DA_CMED, *precos)}


def ler_cmed(caminho: Path) -> ListaDaCmed:
    """A lista de preços fábrica e máximos de venda ao governo (PMVG). A lista ao consumidor (PMC) tem outras colunas e é recusada."""
    with abrir_planilha(caminho) as planilha:
        textos = [texto for _, celulas in planilha.linhas(ABA_DO_CABECALHO) for texto in celulas.values()]
        datas = {achado[1] for texto in textos if (achado := _PUBLICADA.match(texto.strip()))}
        if len(datas) != 1:
            _recusar("O cabeçalho da lista da CMED não diz quando ela foi publicada")
        linhas = planilha.linhas(ABA_DA_LISTA)
        colunas = _colunas(next(linhas, (0, {}))[1])
        apresentacoes = tuple(_apresentacao(celulas, colunas, f"linha {numero}") for numero, celulas in linhas)
    if not apresentacoes or len({item.ggrem for item in apresentacoes}) != len(apresentacoes):
        _recusar("A lista da CMED está vazia ou repete um código GGREM")
    return ListaDaCmed(_dia(datas.pop(), "data de publicação"), apresentacoes)


def _apresentacao(celulas: dict[str, str], colunas: dict[str, str], onde: str) -> Apresentacao:
    def valor(coluna: str) -> str | None:
        texto = " ".join(celulas.get(colunas[coluna], "").split())
        return None if texto in ("", "-") else texto

    def sim(coluna: str) -> bool:
        if valor(coluna) not in _SIM_OU_NAO:
            _recusar(f"{onde}: {coluna} não é Sim nem Não")
        return _SIM_OU_NAO[valor(coluna)]

    def precos(familia: str) -> tuple[float, ...]:
        # O asterisco marca apresentação isenta de ICMS. A informação está também em CONFAZ 87 e ICMS 0%.
        return tuple(_preco((valor(_coluna_do_preco(familia, aliquota)) or "").removesuffix("*"), f"{onde}, {familia}") for aliquota in ALIQUOTAS)

    substancia, produto, apresentacao, ggrem = (valor(coluna) for coluna in ("SUBSTÂNCIA", "PRODUTO", "APRESENTAÇÃO", "CÓDIGO GGREM"))
    eans = tuple(ean for ean in map(valor, ("EAN 1", "EAN 2", "EAN 3")) if ean)
    if not (substancia and produto and apresentacao) or not re.fullmatch(r"[0-9]{15}", ggrem or ""):
        _recusar(f"{onde}: falta a substância, o produto, a apresentação ou o código GGREM")
    if valor("REGIME DE PREÇO") not in (REGULADO, LIBERADO) or not all(re.fullmatch(r"[0-9]{8,14}", ean) for ean in eans):
        _recusar(f"{onde}: regime de preço ou EAN fora do contrato")
    pf, pmvg = precos("PF"), precos("PMVG")
    if any(governo > fabrica for fabrica, governo in zip(pf, pmvg)):
        _recusar(f"{onde}: o PMVG é maior que o PF")
    return Apresentacao(tuple(parte.strip() for parte in substancia.split(";")), produto, apresentacao, ggrem, valor("REGISTRO"), eans,
                        valor("TIPO DE PRODUTO (STATUS DO PRODUTO)"), valor("REGIME DE PREÇO"), sim("RESTRIÇÃO HOSPITALAR"), sim("CAP"),
                        sim("CONFAZ 87"), sim("ICMS 0%"), valor("ANÁLISE RECURSAL"), pf, pmvg)


def limite_para_o_governo(item: Apresentacao, aliquota: str) -> tuple[float, str] | None:
    """O valor máximo da embalagem numa venda ao governo e a coluna de onde ele sai. None quando o preço é liberado."""
    if aliquota not in ALIQUOTAS:
        raise ValueError("Alíquota fora da lista da CMED")
    if item.regime == LIBERADO:
        return None
    return ((item.pmvg, "PMVG") if item.cap else (item.pf, "PF"))[0][ALIQUOTAS.index(aliquota)], "PMVG" if item.cap else "PF"


def unidades_na_embalagem(apresentacao: str) -> tuple[str, int] | None:
    """Unidade e quantidade de um sólido oral, ou None na dúvida.

    "500 MG COM REV CT BL AL PLAS X 30" são 30 comprimidos. Em "100 MG COM CT 50 STR X 10" não dá para saber se são 10 ou 500.
    """
    achado = _SOLIDO.fullmatch(" ".join(apresentacao.split()))
    return (_UNIDADE_DO_SOLIDO[achado[1]], int(achado[3])) if achado and int(achado[3]) else None


# ---------- comparação ----------

SEM_REFERENCIA = "não há referência para o produto nesse mês e lugar"
PRECO_INVALIDO = "o preço da compra não é um número maior que zero"
UNIDADE_DESCONHECIDA = "a unidade da compra não tem equivalente conhecido"
OUTRA_UNIDADE = "a unidade da compra não é a da referência"
OUTRA_DATA = "a compra é de fora do período da referência"
OUTRA_UF = "a compra é de outra UF"
OUTRA_ALIQUOTA = "a alíquota de ICMS da compra não é a da referência"

RESSALVA_DA_ANP = "preço de bomba da ANP: varejo no mês e na UF, não preço de licitação nem de atacado"

# Unidades escritas como nas duas consultas do Compras.gov.br. O que não está aqui não é comparado.
_UNIDADES_DA_COMPRA = {"L": LITRO, "LITRO": LITRO, "M3": METRO_CUBICO, "METRO CUBICO": METRO_CUBICO, "BOTIJAO 13 KG": BOTIJAO,
                       "COMPR": COMPRIMIDO, "COMPRIMIDO": COMPRIMIDO, "CAPSULA": CAPSULA, "DRAGEA": DRAGEA}


@dataclass(frozen=True)
class Referencia:
    """Um valor oficial e onde ele vale. `faixa` é do 1º ao 3º quartil na ANP; na CMED só tem o limite de cima."""
    fonte: str
    produto: str
    unidade: str
    valor: float
    faixa: tuple[float | None, float | None]
    de: date
    ate: date
    ressalva: str
    uf: str | None = None
    aliquota: str | None = None


class Compra(NamedTuple):
    """`unidade` é a unidade física, de `unidade_fisica`. A CMED pede a alíquota de ICMS; a ANP, a UF."""
    preco: float | None
    unidade: str | None
    dia: date | None
    uf: str | None = None
    aliquota: str | None = None


class Comparacao(NamedTuple):
    """`razao` é o preço da compra dividido pelo valor da referência, ou None com o `motivo`."""
    razao: float | None
    motivo: str | None
    valor_de_referencia: float | None = None
    faixa: tuple[float | None, float | None] | None = None
    unidade: str | None = None
    ressalva: str | None = None


def unidade_fisica(texto: str | None) -> str | None:
    """"Botijão 13,00 KG", "L" e "COMPR" nas unidades daqui. None para o que não é uma medida só, como "UNIDADE", "FRASCO" e "CAIXA"."""
    escrita = " ".join(sem_acentos(str(texto or "")).upper().split())
    return _UNIDADES_DA_COMPRA.get(re.sub(r"([0-9]+)[.,]0+\b", r"\1", escrita))


def referencia_da_anp(resumos: dict[tuple[str, str, str], ResumoDaAnp], mes: str, uf: str, produto: str) -> Referencia | None:
    """O resumo do mês e da UF, ou None quando ele não existe ou tem postos de menos."""
    resumo = resumos.get((mes, uf, produto))
    if resumo is None or resumo.postos < MINIMO_DE_POSTOS:
        return None
    ano, numero = int(mes[:4]), int(mes[5:])
    return Referencia("ANP", produto, resumo.unidade, resumo.mediana, (resumo.q1, resumo.q3), date(ano, numero, 1),
                      date(ano, numero, monthrange(ano, numero)[1]), RESSALVA_DA_ANP, uf=uf)


def referencia_da_cmed(lista: ListaDaCmed, item: Apresentacao, aliquota: str, unidade: str, ate: date) -> Referencia | None:
    """O limite de uma apresentação, por embalagem ou por comprimido, cápsula ou drágea. None se não há limite ou não dá para dividir.

    `ate` é o último dia em que se sabe que a lista valia: a véspera da seguinte ou, na mais nova, o dia em que foi baixada.
    """
    limite = limite_para_o_governo(item, aliquota)
    conteudo = (EMBALAGEM, 1) if unidade == EMBALAGEM else unidades_na_embalagem(item.apresentacao)
    if limite is None or conteudo is None or conteudo[0] != unidade:
        return None
    if ate < lista.publicada_em:
        raise ValueError("O fim da vigência é anterior à publicação da lista")
    valor = round(limite[0] / conteudo[1], 4)
    ressalva = f"{limite[1]} da CMED com ICMS {aliquota}: limite regulatório de venda ao governo, não preço de mercado"
    if item.icms_zero or item.confaz_87:
        ressalva += "; a lista marca a apresentação como isenta de ICMS, e a alíquota depende do estado"
    if item.analise_recursal:
        ressalva += "; a lista traz uma nota sobre este preço em Análise Recursal"
    return Referencia("CMED", item.produto, unidade, valor, (None, valor), lista.publicada_em, ate, ressalva, aliquota=aliquota)


def comparar_com_referencia(compra: Compra, referencia: Referencia | None) -> Comparacao:
    """Razão entre os dois preços, se eles medem a mesma coisa. A ressalva acompanha também a recusa."""
    if referencia is None:
        return Comparacao(None, SEM_REFERENCIA)
    preco_valido = isinstance(compra.preco, (int, float)) and not isinstance(compra.preco, bool) and 0 < compra.preco < math.inf
    recusas = ((not preco_valido, PRECO_INVALIDO), (compra.unidade is None, UNIDADE_DESCONHECIDA),
               (compra.unidade != referencia.unidade, OUTRA_UNIDADE),
               (compra.dia is None or not referencia.de <= compra.dia <= referencia.ate, OUTRA_DATA),
               (referencia.uf is not None and compra.uf != referencia.uf, OUTRA_UF),
               (referencia.aliquota is not None and compra.aliquota != referencia.aliquota, OUTRA_ALIQUOTA))
    motivo = next((texto for recusa, texto in recusas if recusa), None)
    razao = None if motivo else round(compra.preco / referencia.valor, 4)
    return Comparacao(razao, motivo, referencia.valor, referencia.faixa, referencia.unidade, referencia.ressalva)
