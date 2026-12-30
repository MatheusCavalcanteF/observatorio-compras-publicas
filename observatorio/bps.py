"""Preços do Banco de Preços em Saúde (BPS), em que estados e municípios registram compras de medicamentos e dispositivos médicos. Só biblioteca
padrão, sem rede.

Nenhuma página do site usa este módulo ainda. A medição 24 mostra de onde vêm os arquivos e o que eles permitem comparar.

O arquivo
---------
O portal de dados abertos do SUS publica um zip por ano, com um CSV dentro, refeito todo dia. Cada linha é um item de uma compra, com o código
do catálogo de materiais (CATMAT), o mesmo do Compras.gov.br. O dicionário do portal define o preço unitário como o preço pago por unidade do
item. Quem digita é o comprador, e nada no arquivo diz se alguém conferiu.

`vl_capacidade` vem em centésimos: 100.0 numa ampola de 1 ml. `ler_precos` divide por cem e confere o resultado com a unidade por extenso, que
a fonte escreve em outra coluna ("AMPOLA 1,00 ML"). Se as duas deixarem de bater, a leitura para.

O arquivo não traz link para o registro original nem a chave do Compras.gov.br ou do PNCP. Parte dos compradores também usa o Compras.gov.br, e
a mesma compra pode estar nas duas fontes: juntar as duas sem tratar isso conta compra em dobro.

Privacidade
-----------
O campo de observação é texto livre e, nas compras feitas por ordem judicial, às vezes identifica o paciente. `ler_precos` não lê esse campo e
deixa de fora toda compra judicial, porque o medicamento, o município e a data já dizem muito sobre uma pessoa só.

O fornecedor precisa ter CNPJ válido, mas nem o CNPJ nem o nome dele saem daqui: a razão social de empresário individual traz nome e às vezes
CPF. O fabricante não é lido. A compra e o comprador saem como números de ordem, que só servem para contar dentro da mesma leitura. A
descrição que traz um número no formato de CPF descarta o registro. Por causa do conteúdo, o zip só é lido se estiver em `dados/` ou fora de
qualquer repositório.

As mensagens de erro dizem o arquivo, a linha e o campo, nunca o conteúdo.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import NamedTuple

from investigacao.comum import em_pasta_versionada
from investigacao.documento import cnpj_valido, normalizar_documento
from investigacao.privacidade import FORMA_DE_CPF
from investigacao.texto import normalizar_unidade
from observatorio import licitacon
from observatorio.referencias import UFS

LIMITE_ABERTO = 1_000_000_000  # bytes de um ano já descompactado: o maior dos lidos tem 52 milhões

COLUNAS = tuple("""
    ano_compra cnpj_instituicao sg_uf ds_esfera dt_compra dt_insercao validade_compra co_catmat ds_item co_pdm co_classe no_classe fg_generico
    tp_compra sg_unidade_medida cnpj_fornecedor no_fornecedor cnpj_fabricante no_fabricante qt_medicamento ds_observacao no_instituicao
    no_municipio un_medida_capacidade no_pdm nu_processo_compra nu_ata un_fornecimento registro_anvisa modalidade vl_capacidade
    vl_preco_unitario vl_preco_total co_seq_bps""".split())
POSICAO = {coluna: posicao for posicao, coluna in enumerate(COLUNAS)}

PRIVADA = "PRIVADA"
ESFERAS = frozenset({"MUNICIPAL", "ESTADUAL", "FEDERAL", PRIVADA})  # o BPS também recebe compra de instituição privada
JUDICIAL = "JUDICIAL"
TIPOS = frozenset({"ADMINISTRATIVA", JUDICIAL})

# Por que um registro fica de fora. Vale o primeiro motivo desta ordem.
COMPRADOR_PRIVADO, POR_ORDEM_JUDICIAL = "comprador que não é público", "compra por ordem judicial"
FORNECEDOR_SEM_CNPJ, CPF_NO_TEXTO = "fornecedor sem CNPJ válido", "descrição com número no formato de CPF"
SEM_UNIDADE = "sem unidade de fornecimento"
SEM_PRECO, SEM_QUANTIDADE = "preço que não é maior que zero", "quantidade que não é maior que zero"
NAO_FECHA = "preço vezes quantidade não dá o total"
MOTIVOS = (COMPRADOR_PRIVADO, POR_ORDEM_JUDICIAL, FORNECEDOR_SEM_CNPJ, CPF_NO_TEXTO, SEM_UNIDADE, SEM_PRECO, SEM_QUANTIDADE, NAO_FECHA)
REGISTROS, ACEITOS = "registros", "aceitos"

_ANO = re.compile(r"20[0-9]{2}")
_INTEIRO = re.compile(r"[0-9]{1,15}")
_CATMAT = re.compile(r"[0-9]{6}")
_DECIMAL = re.compile(r"[0-9]{1,15}(?:\.[0-9]{1,10})?")
_DIA = re.compile(r"([0-9]{2})/([0-9]{2})/([0-9]{4})")
_MEDIDA = re.compile(r"[A-Z0-9]{1,8}")
_ANVISA = re.compile(r"[0-9]{13}")
_CPF = FORMA_DE_CPF


class BpsInvalido(ValueError):
    """O arquivo não segue o contrato. A mensagem diz o arquivo, a linha e o campo, nunca o conteúdo: há nome de pessoa nele."""


class PrecoEmSaude(NamedTuple):
    """O preço pago por um item, sem nada do fornecedor nem do paciente. `compra` e `comprador` são números de ordem da leitura."""
    registro: int
    codigo: int
    descricao: str
    unidade: str
    capacidade: float | None
    medida: str | None
    quantidade: int
    preco: float
    data: str
    inserido_em: str | None
    uf: str
    municipio: str
    esfera: str
    modalidade: str
    registro_anvisa: str | None
    compra: int
    comprador: int


def _recusar(motivo: str):
    raise BpsInvalido(motivo) from None


# ---------- leitura ----------

@contextmanager
def _abrir(caminho: Path) -> Iterator[tuple[str, zipfile.ZipFile]]:
    """O nome do CSV e o zip, conferido por fora: lugar, conteúdo, tamanho e senha."""
    if em_pasta_versionada(caminho):
        _recusar("O zip do BPS tem dado de pessoa física: ele só pode ficar em dados/ ou fora de qualquer repositório")
    try:
        with zipfile.ZipFile(caminho) as pacote:
            membros = pacote.infolist()
            if len(membros) != 1 or not re.fullmatch(r"20[0-9]{2}\.csv", membros[0].filename):
                _recusar("O zip do BPS não tem um CSV só, com o ano no nome")
            if membros[0].file_size > LIMITE_ABERTO or membros[0].flag_bits & 1:
                _recusar(f"{membros[0].filename}: tem senha ou é grande demais")
            if membros[0].compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                _recusar("O arquivo do BPS não é um zip íntegro")
            yield membros[0].filename, pacote
    except OSError:
        _recusar("O zip do BPS não pôde ser lido")
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError):
        _recusar("O arquivo do BPS não é um zip íntegro")


def linhas(caminho: Path) -> Iterator[tuple[str, list[str]]]:
    """Onde a linha está ("2026.csv, linha 2") e os campos dela, já depois do cabeçalho, conferido inteiro.

    Os campos são os da fonte, com nomes, documentos e a observação: quem chama não pode deixar nenhum deles sair. O teto por linha é o do
    leitor do LicitaCon.
    """
    with _abrir(caminho) as (nome, pacote):
        try:
            with pacote.open(nome) as bruto, io.TextIOWrapper(bruto, encoding="utf-8", newline="") as texto:
                leitor = licitacon.com_teto(texto, nome, ";")
                _, cabecalho = next(leitor, (0, ()))
                if tuple(cabecalho) != COLUNAS:
                    _recusar(f"{nome}: o cabeçalho não é o esperado")
                for numero, campos in leitor:
                    if len(campos) != len(COLUNAS):
                        _recusar(f"{nome}, linha {numero}: número de colunas diferente do cabeçalho")
                    yield f"{nome}, linha {numero}", campos
        except licitacon.LicitaconInvalido as erro:
            _recusar(str(erro))
        except (UnicodeDecodeError, csv.Error):
            _recusar(f"{nome}: não é um CSV em UTF-8")


class _Leitor:
    """Converte os campos de uma linha e diz onde ela está quando algum não serve."""

    def __init__(self, onde: str, campos: list[str]):
        self.onde, self.campos = onde, campos

    def texto(self, coluna: str) -> str:
        return " ".join(self.campos[POSICAO[coluna]].split())

    def casar(self, coluna: str, desenho: re.Pattern, o_que: str) -> str:
        valor = self.texto(coluna)
        if not desenho.fullmatch(valor):
            _recusar(f"{self.onde}: {coluna} não é {o_que}")
        return valor

    def inteiro(self, coluna: str) -> int:
        return int(self.casar(coluna, _INTEIRO, "um inteiro"))

    def decimal(self, coluna: str) -> float:
        return float(self.casar(coluna, _DECIMAL, "um decimal"))

    def um_de(self, coluna: str, valores: frozenset[str]) -> str:
        if self.texto(coluna) not in valores:
            _recusar(f"{self.onde}: {coluna} tem um valor fora da lista conhecida")
        return self.texto(coluna)

    def preenchido(self, coluna: str) -> str:
        if not self.texto(coluna):
            _recusar(f"{self.onde}: {coluna} está vazio")
        return self.texto(coluna)

    def dia(self, coluna: str) -> str:
        dia, mes, ano = self.casar(coluna, _DIA, "um dia DD/MM/AAAA").split("/")
        try:
            return date(int(ano), int(mes), int(dia)).isoformat()
        except ValueError:
            _recusar(f"{self.onde}: {coluna} não é um dia do calendário")

    def embalagem(self) -> tuple[str, float | None, str | None]:
        """Unidade, capacidade e medida: ("FRASCO", 100.0, "ML") ou ("COMPRIMIDO", None, None). Sem unidade, a primeira vem vazia."""
        unidade, capacidade, medida = self.texto("un_fornecimento"), None, None
        completa = unidade
        if self.texto("vl_capacidade") or self.texto("sg_unidade_medida"):
            capacidade, medida = self.decimal("vl_capacidade") / 100, self.casar("sg_unidade_medida", _MEDIDA, "uma sigla de medida")
            completa = f"{unidade} {f'{capacidade:.2f}'.replace('.', ',')} {medida}"
        if self.texto("un_medida_capacidade") != (completa if unidade else ""):
            _recusar(f"{self.onde}: un_medida_capacidade não bate com a unidade e a capacidade")
        return normalizar_unidade(unidade), capacidade, medida


def _fecha(preco: float, quantidade: int, total: float) -> bool:
    """Se preço vezes quantidade dá o total, com folga de um centavo ou de 1%, pelo arredondamento do preço."""
    return abs(preco * quantidade - total) <= max(0.01, 0.01 * total)


def ler_precos(caminhos: Iterable[Path], contagem: Counter | None = None) -> Iterator[PrecoEmSaude]:
    """Os preços das compras públicas que não são judiciais. `contagem` recebe quantos registros foram lidos, aceitos e deixados, por motivo.

    Passe de uma vez todos os anos que vão ser juntados: os números de ordem só valem dentro de uma leitura. A descrição é a do catálogo, mas vem
    da fonte: é texto não confiável, a escapar em qualquer página.
    """
    contagem = Counter() if contagem is None else contagem
    vistos: set[int] = set()
    compras: dict[tuple[str, str], int] = {}
    compradores: dict[str, int] = {}
    for caminho in caminhos:
        for onde, campos in linhas(caminho):
            linha = _Leitor(onde, campos)
            registro = linha.inteiro("co_seq_bps")
            if registro in vistos:
                _recusar(f"{onde}: registro repetido")
            vistos.add(registro)
            contagem[REGISTROS] += 1
            dia, embalagem = linha.dia("dt_compra"), linha.embalagem()
            if not linha.casar("ano_compra", _ANO, "um ano") == dia[:4] == onde[:4]:
                _recusar(f"{onde}: ano_compra, dt_compra e o nome do arquivo não dizem o mesmo ano")
            if motivo := _motivo_de_fora(linha, embalagem[0]):
                contagem[motivo] += 1
                continue
            instituicao, processo = normalizar_documento(linha.texto("cnpj_instituicao")), linha.texto("nu_processo_compra")
            if not cnpj_valido(instituicao):
                _recusar(f"{onde}: cnpj_instituicao não é um CNPJ válido")
            preco = PrecoEmSaude(
                registro, int(linha.casar("co_catmat", _CATMAT, "um código de material")), linha.preenchido("ds_item"), *embalagem,
                linha.inteiro("qt_medicamento"), linha.decimal("vl_preco_unitario"), dia,
                linha.dia("dt_insercao") if linha.texto("dt_insercao") else None, linha.um_de("sg_uf", UFS), linha.preenchido("no_municipio"),
                linha.texto("ds_esfera"), linha.preenchido("modalidade"),
                linha.casar("registro_anvisa", _ANVISA, "um registro da Anvisa") if linha.texto("registro_anvisa") else None,
                # Sem o número do processo, não dá para saber o que foi comprado junto: cada registro conta como uma compra.
                compras.setdefault((instituicao, processo or f"registro {registro}"), len(compras) + 1),
                compradores.setdefault(instituicao, len(compradores) + 1))
            contagem[ACEITOS] += 1
            yield preco


def _motivo_de_fora(linha: _Leitor, unidade: str) -> str | None:
    esfera, tipo = linha.um_de("ds_esfera", ESFERAS), linha.um_de("tp_compra", TIPOS)
    if esfera == PRIVADA:
        return COMPRADOR_PRIVADO
    if tipo == JUDICIAL:
        return POR_ORDEM_JUDICIAL
    if not cnpj_valido(linha.texto("cnpj_fornecedor")):
        return FORNECEDOR_SEM_CNPJ
    if _CPF.search(linha.texto("ds_item")):
        return CPF_NO_TEXTO
    if not unidade:
        return SEM_UNIDADE
    preco, quantidade = linha.decimal("vl_preco_unitario"), linha.inteiro("qt_medicamento")
    if preco <= 0:
        return SEM_PRECO
    if quantidade <= 0:
        return SEM_QUANTIDADE
    return None if _fecha(preco, quantidade, linha.decimal("vl_preco_total")) else NAO_FECHA
