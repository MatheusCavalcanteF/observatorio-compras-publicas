"""Preços homologados do LicitaCon, o sistema em que os órgãos do Rio Grande do Sul declaram licitações ao TCE-RS. Só biblioteca padrão, sem rede.

Nenhuma página do site usa este módulo ainda. A medição 23 mostra de onde vêm os arquivos e o que eles permitem comparar.

O arquivo
---------
O TCE-RS publica um zip por ano e um por órgão, com um CSV por tabela. Três delas bastam aqui: `licitacao.csv`, `lote.csv` e `item.csv`. O
manual do leiaute define `VL_UNITARIO_HOMOLOGADO` como o valor unitário do item na proposta vencedora. É preço de uma proposta aceita, não
de uma nota fiscal, e os dados são declarados pelo órgão, sem análise do tribunal.

Dispensa, inexigibilidade e adesão a ata não têm valor homologado. Pelo manual, o campo do valor estimado pode trazer nelas o preço
contratado, mas ele não diz em quais; por isso elas ficam de fora, contadas. Também fica de fora o item que tem valor mas não foi adjudicado
no nível em que a licitação foi julgada: item, lote ou global.

O que falta para comparar com o Compras.gov.br é o código de catálogo. O item só tem um texto livre, escrito por cada órgão, e a família e a
subfamília do leiaute são opcionais e quase sempre vazias.

Privacidade
-----------
O zip traz CPF sem máscara e, em poucos casos, nome, endereço e telefone de pessoa física. `ler_precos` não abre as tabelas de pessoas, de
propostas nem de comissões, e só aceita o item em que os documentos informados, no item, no lote e na licitação, são todos CNPJ e há pelo
menos um. Do que fica, nenhum documento é devolvido, nem o de empresa: quem for publicar fornecedor precisa passar por `fornecedores.py`. A
descrição que traz um número no formato de CPF também descarta o item. Por causa do conteúdo, o zip só é lido se estiver em `dados/` ou fora
de qualquer repositório.

As mensagens de erro dizem a tabela, a linha e o campo, nunca o conteúdo.
"""
from __future__ import annotations

import csv
import io
import math
import re
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import NamedTuple, TextIO

from investigacao.comum import em_pasta_versionada
from investigacao.privacidade import FORMA_DE_CPF

LICITACAO, LOTE, ITEM = "licitacao.csv", "lote.csv", "item.csv"
LIMITE_ABERTO = 5_000_000_000  # bytes por tabela, já descompactada
LIMITE_DA_LINHA = 1_000_000  # caracteres de uma linha do CSV, contadas as quebras entre aspas

# As colunas de cada tabela, na ordem do arquivo. O cabeçalho de lote e item repete TP_DOCUMENTO e NR_DOCUMENTO: o primeiro par é do vencedor
# e o segundo, do fornecedor, na ordem do manual.
COLUNAS = {
    LICITACAO: tuple("""
        CD_ORGAO NM_ORGAO NR_LICITACAO ANO_LICITACAO CD_TIPO_MODALIDADE NR_COMISSAO ANO_COMISSAO TP_COMISSAO NR_PROCESSO ANO_PROCESSO TP_OBJETO
        CD_TIPO_FASE_ATUAL TP_LICITACAO TP_NIVEL_JULGAMENTO DT_AUTORIZACAO_ADESAO TP_CARACTERISTICA_OBJETO TP_NATUREZA TP_REGIME_EXECUCAO
        BL_PERMITE_SUBCONTRATACAO TP_BENEFICIO_MICRO_EPP TP_FORNECIMENTO TP_ATUACAO_REGISTRO NR_LICITACAO_ORIGINAL ANO_LICITACAO_ORIGINAL
        NR_ATA_REGISTRO_PRECO DT_ATA_REGISTRO_PRECO PC_TAXA_RISCO TP_EXECUCAO TP_DISPUTA TP_PREQUALIFICACAO BL_INVERSAO_FASES TP_RESULTADO_GLOBAL
        CNPJ_ORGAO_GERENCIADOR NM_ORGAO_GERENCIADOR DS_OBJETO CD_TIPO_FUNDAMENTACAO NR_ARTIGO DS_INCISO DS_LEI DT_INICIO_INSCR_CRED
        DT_FIM_INSCR_CRED DT_INICIO_VIGEN_CRED DT_FIM_VIGEN_CRED VL_LICITACAO BL_ORCAMENTO_SIGILOSO BL_RECEBE_INSCRICAO_PER_VIG
        BL_PERMITE_CONSORCIO DT_ABERTURA DT_HOMOLOGACAO DT_ADJUDICACAO BL_LICIT_PROPRIA_ORGAO TP_DOCUMENTO_FORNECEDOR NR_DOCUMENTO_FORNECEDOR
        TP_DOCUMENTO_VENCEDOR NR_DOCUMENTO_VENCEDOR VL_HOMOLOGADO BL_GERA_DESPESA DS_OBSERVACAO PC_TX_ESTIMADA PC_TX_HOMOLOGADA BL_COMPARTILHADA
        BL_COVID19 LINK_LICITACON_CIDADAO DS_JUST_PRESENCIAL BL_PC_MIN_MULHERES_VIOLENCIA""".split()),
    LOTE: tuple("""
        CD_ORGAO NR_LICITACAO ANO_LICITACAO CD_TIPO_MODALIDADE NR_LOTE DS_LOTE VL_ESTIMADO VL_HOMOLOGADO TP_RESULTADO_LOTE TP_DOCUMENTO NR_DOCUMENTO
        TP_DOCUMENTO NR_DOCUMENTO TP_BENEFICIO_MICRO_EPP PC_TX_ESTIMADA PC_TX_HOMOLOGADA""".split()),
    ITEM: tuple("""
        CD_ORGAO NR_LICITACAO ANO_LICITACAO CD_TIPO_MODALIDADE NR_LOTE NR_ITEM NR_ITEM_ORIGINAL DS_ITEM QT_ITENS SG_UNIDADE_MEDIDA
        VL_UNITARIO_ESTIMADO VL_TOTAL_ESTIMADO DT_REF_VALOR_ESTIMADO PC_BDI_ESTIMADO PC_ENCARGOS_SOCIAIS_ESTIMADO CD_FONTE_REFERENCIA
        DS_FONTE_REFERENCIA TP_RESULTADO_ITEM VL_UNITARIO_HOMOLOGADO VL_TOTAL_HOMOLOGADO PC_BDI_HOMOLOGADO PC_ENCARGOS_SOCIAIS_HOMOLOGADO TP_ORCAMENTO
        CD_TIPO_FAMILIA CD_TIPO_SUBFAMILIA TP_DOCUMENTO NR_DOCUMENTO TP_DOCUMENTO NR_DOCUMENTO TP_BENEFICIO_MICRO_EPP PC_TX_ESTIMADA
        PC_TX_HOMOLOGADA BL_COVID19""".split())}
# TP_DOCUMENTO do vencedor e do fornecedor no lote e no item, onde o nome da coluna se repete.
_TIPO_DO_DOCUMENTO = {LOTE: (9, 11), ITEM: (25, 27)}

COMPRAS = "COM"  # TP_OBJETO; os outros são obras, serviços, locações, concessões e a mistura de compras com serviços
CNPJ = "J"  # TP_DOCUMENTO; os outros são CPF, documento de estrangeiro e identificador provisório
ADJUDICADO = "A"  # resultado do item, do lote ou da licitação; os outros são deserto, fracassado, anulado e revogado
SEM_HOMOLOGACAO = frozenset({"PRD", "PRI", "RPO", "CPC", "MAI", "CPP"})  # modalidades em que o manual manda não informar o homologado

# Por que um item fica de fora. Vale o primeiro motivo desta ordem.
OUTRO_OBJETO, CONTRATACAO_DIRETA = "objeto que não é só compra", "modalidade sem valor homologado"
SEM_PRECO, NAO_ADJUDICADO = "sem preço homologado acima de zero", "sem adjudicação no nível do julgamento"
EM_PORCENTAGEM, SEM_QUANTIDADE = "unidade em porcentagem", "quantidade que não é maior que zero"
VENCEDOR_SEM_CNPJ, CPF_NO_TEXTO = "vencedor que não é CNPJ ou não foi informado", "descrição com número no formato de CPF"
NAO_FECHA = "preço vezes quantidade não dá o total"
MOTIVOS = (OUTRO_OBJETO, CONTRATACAO_DIRETA, SEM_PRECO, NAO_ADJUDICADO, EM_PORCENTAGEM, SEM_QUANTIDADE, VENCEDOR_SEM_CNPJ, CPF_NO_TEXTO,
           NAO_FECHA)
ITENS, ACEITOS = "itens", "aceitos"

_INTEIRO = re.compile(r"[0-9]{1,12}")
_NUMERO = re.compile(r"[0-9]{1,20}(?:\.[0-9]{1,10})?")
_DECIMAL = re.compile(r"-?[0-9]*\.?[0-9]+")
_DIA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SIGLA = re.compile(r"[A-Z0-9]{1,5}|%")
_LINK = re.compile(r"https://portal\.tce\.rs\.gov\.br/aplicprod/f\?p=[A-Za-z0-9:,_&=-]+")
_CPF = FORMA_DE_CPF


class LicitaconInvalido(ValueError):
    """O arquivo não segue o contrato. A mensagem diz a tabela, a linha e o campo, nunca o conteúdo: há CPF e nome de pessoa nele."""


class Chave(NamedTuple):
    """Uma licitação. O mesmo número se repete entre órgãos, anos e modalidades, e alguns têm ponto, então ele fica como texto."""
    orgao: int
    numero: str
    ano: int
    modalidade: str


class PrecoHomologado(NamedTuple):
    """O preço unitário de um item na proposta vencedora, sem nada do fornecedor. `data` é a da homologação, ou None."""
    licitacao: Chave
    lote: int
    item: int
    descricao: str
    unidade: str
    quantidade: float
    preco: float
    data: str | None
    link: str


class _Licitacao(NamedTuple):
    objeto: str
    data: str | None
    link: str
    nivel: str
    resultado: str
    tipos: frozenset[str]


class _Lote(NamedTuple):
    resultado: str
    tipos: frozenset[str]


_SEM_LOTE = _Lote("", frozenset())


def _recusar(motivo: str):
    raise LicitaconInvalido(motivo) from None


# ---------- leitura das tabelas ----------

@contextmanager
def abrir(caminho: Path) -> Iterator[zipfile.ZipFile]:
    """O zip, conferido por fora: lugar, tabelas presentes, tamanho e senha."""
    if em_pasta_versionada(caminho):
        _recusar("O zip do LicitaCon tem dado de pessoa física: ele só pode ficar em dados/ ou fora de qualquer repositório")
    try:
        with zipfile.ZipFile(caminho) as pacote:
            for tabela in COLUNAS:
                conferir_membro(pacote, tabela)
            yield pacote
    except OSError:
        _recusar("O zip do LicitaCon não pôde ser lido")
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError):
        _recusar("O arquivo do LicitaCon não é um zip íntegro")


def conferir_membro(pacote: zipfile.ZipFile, tabela: str) -> None:
    if tabela not in pacote.namelist():
        _recusar(f"O zip do LicitaCon não tem {tabela}")
    membro = pacote.getinfo(tabela)
    if membro.file_size > LIMITE_ABERTO or membro.flag_bits & 1:
        _recusar(f"{tabela}: tem senha ou é grande demais")
    if membro.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        _recusar(f"{tabela}: não está num zip íntegro")


def com_teto(texto: TextIO, nome: str, separador: str = ",") -> Iterator[tuple[int, list[str]]]:
    """Número da linha e campos de um CSV. A linha acima de LIMITE_DA_LINHA para durante a leitura, sem chegar inteira à memória."""
    lido, inicio = 0, 1

    def pedacos() -> Iterator[str]:
        nonlocal lido
        while pedaco := texto.readline(LIMITE_DA_LINHA + 1):
            lido += len(pedaco)
            if lido > LIMITE_DA_LINHA:
                _recusar(f"{nome}, linha {inicio}: passa de {LIMITE_DA_LINHA} caracteres")
            yield pedaco

    leitor = csv.reader(pedacos(), delimiter=separador, strict=True)
    for campos in leitor:
        lido, inicio = 0, leitor.line_num + 1
        yield leitor.line_num, campos


class LinhasComTeto:
    """As linhas de `com_teto` na forma do csv.reader: a iteração dá só os campos, e `line_num` diz onde termina a última lida."""

    def __init__(self, texto: TextIO, nome: str, separador: str = ","):
        self._linhas, self.line_num = com_teto(texto, nome, separador), 0

    def __iter__(self) -> LinhasComTeto:
        return self

    def __next__(self) -> list[str]:
        self.line_num, campos = next(self._linhas)
        return campos


def linhas(pacote: zipfile.ZipFile, tabela: str) -> Iterator[tuple[int, list[str]]]:
    """Número da linha e campos de uma tabela, já depois do cabeçalho, conferido inteiro."""
    try:
        with pacote.open(tabela) as bruto, io.TextIOWrapper(bruto, encoding="utf-8-sig", newline="") as texto:
            leitor = com_teto(texto, tabela)
            _, cabecalho = next(leitor, (0, ()))
            if tuple(cabecalho) != COLUNAS[tabela]:
                _recusar(f"{tabela}: o cabeçalho não é o esperado")
            for numero, campos in leitor:
                if len(campos) != len(COLUNAS[tabela]):
                    _recusar(f"{tabela}, linha {numero}: número de colunas diferente do cabeçalho")
                yield numero, campos
    except (UnicodeDecodeError, csv.Error):
        _recusar(f"{tabela}: não é um CSV em UTF-8")


class _Leitor:
    """Converte os campos de uma linha e diz onde ela está quando algum não serve."""

    def __init__(self, tabela: str, linha: int, campos: list[str]):
        self.onde, self.campos = f"{tabela}, linha {linha}", campos
        self.posicao = _POSICAO[tabela]

    def texto(self, coluna: str) -> str:
        return self.campos[self.posicao[coluna]].strip()

    def _casar(self, coluna: str, desenho: re.Pattern, o_que: str) -> str:
        valor = self.texto(coluna)
        if not desenho.fullmatch(valor):
            _recusar(f"{self.onde}: {coluna} não é {o_que}")
        return valor

    def inteiro(self, coluna: str) -> int:
        return int(self._casar(coluna, _INTEIRO, "um inteiro"))

    def numero(self, coluna: str) -> str:
        return self._casar(coluna, _NUMERO, "um número de licitação")

    def decimal(self, coluna: str) -> float:
        valor = float(self._casar(coluna, _DECIMAL, "um decimal"))
        if not math.isfinite(valor):  # algarismos demais viram infinito
            _recusar(f"{self.onde}: {coluna} é grande demais")
        return valor

    def sigla(self, coluna: str) -> str:
        return self._casar(coluna, _SIGLA, "uma sigla")

    def link(self, coluna: str) -> str:
        return self._casar(coluna, _LINK, "um endereço do LicitaCon Cidadão")

    def dia(self, coluna: str) -> str | None:
        if not self.texto(coluna):
            return None
        valor = self._casar(coluna, _DIA, "um dia AAAA-MM-DD")
        try:
            return date.fromisoformat(valor).isoformat()
        except ValueError:
            _recusar(f"{self.onde}: {coluna} não é um dia do calendário")

    def chave(self) -> Chave:
        return Chave(self.inteiro("CD_ORGAO"), self.numero("NR_LICITACAO"), self.inteiro("ANO_LICITACAO"), self.sigla("CD_TIPO_MODALIDADE"))


_POSICAO = {tabela: {coluna: colunas.index(coluna) for coluna in colunas} for tabela, colunas in COLUNAS.items()}


def _tipos(*documentos: str) -> frozenset[str]:
    """Os tipos de documento informados. Vazio não conta: o vencedor pode estar só no item, só no lote ou só na licitação."""
    return frozenset(tipo.strip() for tipo in documentos) - {""}


def ler_licitacoes(pacote: zipfile.ZipFile) -> dict[Chave, _Licitacao]:
    licitacoes: dict[Chave, _Licitacao] = {}
    for numero, campos in linhas(pacote, LICITACAO):
        linha = _Leitor(LICITACAO, numero, campos)
        chave = linha.chave()
        if chave in licitacoes:
            _recusar(f"{linha.onde}: licitação repetida")
        licitacoes[chave] = _Licitacao(linha.sigla("TP_OBJETO"), linha.dia("DT_HOMOLOGACAO"), linha.link("LINK_LICITACON_CIDADAO"),
                                       linha.texto("TP_NIVEL_JULGAMENTO"), linha.texto("TP_RESULTADO_GLOBAL"),
                                       _tipos(linha.texto("TP_DOCUMENTO_VENCEDOR"), linha.texto("TP_DOCUMENTO_FORNECEDOR")))
    return licitacoes


def _ler_lotes(pacote: zipfile.ZipFile) -> dict[tuple[Chave, int], _Lote]:
    lotes: dict[tuple[Chave, int], _Lote] = {}
    for numero, campos in linhas(pacote, LOTE):
        linha = _Leitor(LOTE, numero, campos)
        chave = linha.chave(), linha.inteiro("NR_LOTE")
        if chave in lotes:
            _recusar(f"{linha.onde}: lote repetido")
        lotes[chave] = _Lote(linha.texto("TP_RESULTADO_LOTE"), _tipos(*(campos[posicao] for posicao in _TIPO_DO_DOCUMENTO[LOTE])))
    return lotes


def _fecha(preco: float, quantidade: float, total: float) -> bool:
    """Se preço vezes quantidade dá o total, com folga de um centavo ou de 1%, pelo arredondamento do preço."""
    calculado = preco * quantidade
    return math.isfinite(calculado) and math.isfinite(total) and abs(calculado - total) <= max(0.01, 0.01 * total)


def ler_precos(caminho: Path, contagem: Counter | None = None) -> Iterator[PrecoHomologado]:
    """Os preços homologados de compras vencidas por CNPJ. `contagem` recebe quantos itens foram lidos, aceitos e deixados, por motivo.

    O item sai com a descrição que o órgão escreveu, só com os espaços arrumados: é texto não confiável, a escapar em qualquer página.
    """
    contagem = Counter() if contagem is None else contagem
    with abrir(caminho) as pacote:
        licitacoes, lotes = ler_licitacoes(pacote), _ler_lotes(pacote)
        vistos: set[tuple[Chave, int, int]] = set()
        for numero, campos in linhas(pacote, ITEM):
            linha = _Leitor(ITEM, numero, campos)
            chave, lote, item = linha.chave(), linha.inteiro("NR_LOTE"), linha.inteiro("NR_ITEM")
            if chave not in licitacoes:
                _recusar(f"{linha.onde}: item de uma licitação que não está em {LICITACAO}")
            if (chave, lote, item) in vistos:
                _recusar(f"{linha.onde}: item repetido")
            vistos.add((chave, lote, item))
            contagem[ITENS] += 1
            licitacao = licitacoes[chave]
            if motivo := _motivo_de_fora(linha, licitacao, lotes.get((chave, lote), _SEM_LOTE)):
                contagem[motivo] += 1
                continue
            contagem[ACEITOS] += 1
            yield PrecoHomologado(chave, lote, item, " ".join(linha.texto("DS_ITEM").split()), linha.sigla("SG_UNIDADE_MEDIDA"),
                                  linha.decimal("QT_ITENS"), linha.decimal("VL_UNITARIO_HOMOLOGADO"), licitacao.data, licitacao.link)


def _motivo_de_fora(linha: _Leitor, licitacao: _Licitacao, lote: _Lote) -> str | None:
    if licitacao.objeto != COMPRAS:
        return OUTRO_OBJETO
    if linha.texto("CD_TIPO_MODALIDADE") in SEM_HOMOLOGACAO:
        return CONTRATACAO_DIRETA
    if not linha.texto("VL_UNITARIO_HOMOLOGADO") or linha.decimal("VL_UNITARIO_HOMOLOGADO") <= 0:
        return SEM_PRECO
    resultado_por_nivel = {"I": linha.texto("TP_RESULTADO_ITEM"), "L": lote.resultado, "G": licitacao.resultado}
    if resultado_por_nivel.get(licitacao.nivel) != ADJUDICADO:
        return NAO_ADJUDICADO
    if linha.texto("SG_UNIDADE_MEDIDA") == "%":
        return EM_PORCENTAGEM
    if linha.decimal("QT_ITENS") <= 0:
        return SEM_QUANTIDADE
    if _tipos(*(linha.campos[posicao] for posicao in _TIPO_DO_DOCUMENTO[ITEM])) | lote.tipos | licitacao.tipos != {CNPJ}:
        return VENCEDOR_SEM_CNPJ
    if _CPF.search(linha.texto("DS_ITEM")):
        return CPF_NO_TEXTO
    if not _fecha(linha.decimal("VL_UNITARIO_HOMOLOGADO"), linha.decimal("QT_ITENS"), linha.decimal("VL_TOTAL_HOMOLOGADO")):
        return NAO_FECHA
    return None
