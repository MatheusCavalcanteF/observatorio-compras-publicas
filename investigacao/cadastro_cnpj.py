"""Leitura dos arquivos do CNPJ da Receita para o cruzamento com os fornecedores.

Por enquanto, só o arquivo de sócios, que serve para achar a sociedade limitada de um sócio só
(decisão de 27/11/2026). Ele traz nome e documento de cada sócio, e o projeto não guarda nenhum
dos dois:

- o zip é lido em fluxo, na ordem em que os bytes chegam da resposta, sem ser gravado em disco
  nem no cache;
- de cada linha só saem o CNPJ básico e o tipo do sócio, e só para os CNPJs de interesse (os dos
  fornecedores). As outras colunas são descartadas na mesma volta do laço;
- mensagens de erro dizem o número da linha e a quantidade de colunas, nunca o conteúdo.

As posições das colunas seguem o leiaute da Receita e ainda não foram conferidas no arquivo real;
a conferência é o primeiro passo do download. Linha com outro número de colunas, CNPJ básico que
não tem 8 dígitos ou tipo de sócio fora de 1, 2 e 3 interrompe a leitura.
"""
from __future__ import annotations

import csv
import io
import re
import struct
import zlib
from collections.abc import Iterable, Iterator

from investigacao.coleta import ErroDeColeta
from investigacao.comum import PASTA_DADOS

# Destino dos arquivos baixados (Empresas, Simples e Naturezas), fora do Git pelo .gitignore.
# Os arquivos de sócios nunca vão para lá: são lidos direto da resposta.
PASTA_DESTINO = PASTA_DADOS / "cnpj"

# Leiaute do arquivo de sócios: CNPJ básico, tipo do sócio (1 pessoa jurídica, 2 pessoa física,
# 3 estrangeiro), nome, documento, qualificação, data de entrada, país, documento, nome e
# qualificação do representante legal, faixa etária.
COLUNAS_SOCIOS = 11
TIPOS_DE_SOCIO = frozenset({"1", "2", "3"})
TIPO_MISTO = "misto"
LIMITE_DESCOMPACTADO = 16 * 1024 ** 3
TAMANHO_DO_BLOCO = 1024 * 1024
_CNPJ_BASICO = re.compile(r"\d{8}")

_CABECALHO_LOCAL = b"PK\x03\x04"
_DIRETORIO_CENTRAL = b"PK\x01\x02"
_DESCRITOR = b"PK\x07\x08"
_SEM_TAMANHO = 0xFFFFFFFF


class ArquivoInvalido(ErroDeColeta):
    """O arquivo da Receita não tem a forma esperada."""


def cnpj_basico(documento) -> str | None:
    """Os 8 primeiros dígitos de um CNPJ, que identificam a empresa na base da Receita."""
    digitos = re.sub(r"\D", "", str(documento or ""))
    return digitos[:8] if len(digitos) == 14 else None


class _Bytes:
    """Lê quantidades exatas de bytes de uma sequência de blocos, sem voltar atrás."""

    def __init__(self, blocos: Iterable[bytes]):
        self._blocos = iter(blocos)
        self._resto = b""

    def proximo(self) -> bytes:
        if self._resto:
            bloco, self._resto = self._resto, b""
            return bloco
        for bloco in self._blocos:
            if bloco:
                return bytes(bloco)
        return b""

    def devolver(self, bloco: bytes) -> None:
        self._resto = bloco + self._resto

    def exatos(self, quantidade: int) -> bytes:
        partes = []
        while quantidade:
            bloco = self.proximo()
            if not bloco:
                raise ArquivoInvalido("O zip terminou antes do esperado")
            partes.append(bloco[:quantidade])
            self.devolver(bloco[quantidade:])
            quantidade -= len(partes[-1])
        return b"".join(partes)


def _tamanho_zip64(extra: bytes) -> int | None:
    """Tamanho descompactado no campo extra ZIP64 (id 1) do cabeçalho local, se houver."""
    while len(extra) >= 4:
        identificador, tamanho = struct.unpack("<HH", extra[:4])
        if identificador == 1 and tamanho >= 8:
            return struct.unpack("<Q", extra[4:12])[0]
        extra = extra[4 + tamanho:]
    return None


def membro_unico(blocos: Iterable[bytes], limite: int = LIMITE_DESCOMPACTADO) -> Iterator[bytes]:
    """Conteúdo descompactado do único arquivo de um zip, em blocos, lendo o zip do começo ao fim.

    Serve para uma resposta HTTP, que não volta atrás: usa o cabeçalho local do arquivo, não o
    diretório central do fim do zip. Aceita só compressão deflate. Ao fim, confere tamanho e CRC e
    recusa um segundo arquivo no zip; o último bloco só sai depois dessa conferência.
    """
    fonte = _Bytes(blocos)
    cabecalho = fonte.exatos(30)
    if cabecalho[:4] != _CABECALHO_LOCAL:
        raise ArquivoInvalido("O arquivo não começa como zip")
    (_versao, bits, metodo, _hora, _data, crc, _compactado, tamanho,
     tamanho_do_nome, tamanho_do_extra) = struct.unpack("<HHHHHIIIHH", cabecalho[4:])
    if bits & 0x1:
        raise ArquivoInvalido("Zip cifrado")
    if metodo != 8:
        raise ArquivoInvalido(f"Compressão {metodo} não suportada; só deflate (8)")
    fonte.exatos(tamanho_do_nome)
    extra = fonte.exatos(tamanho_do_extra)
    zip64 = _tamanho_zip64(extra)
    com_descritor = bool(bits & 0x8)
    if not com_descritor and tamanho == _SEM_TAMANHO:
        if zip64 is None:
            raise ArquivoInvalido("Zip sem o tamanho do arquivo")
        tamanho = zip64

    descompressor = zlib.decompressobj(-zlib.MAX_WBITS)
    crc_lido, total, pendente = 0, 0, b""
    while not descompressor.eof:
        entrada = fonte.proximo()
        if not entrada:
            raise ArquivoInvalido("O zip terminou no meio do arquivo compactado")
        while True:
            try:
                saida = descompressor.decompress(entrada, TAMANHO_DO_BLOCO)
            except zlib.error as erro:
                raise ArquivoInvalido(f"Dado compactado ilegível: {erro}") from None
            if not saida and descompressor.unconsumed_tail:
                raise ArquivoInvalido("A descompressão parou sem consumir o dado compactado")
            entrada = descompressor.unconsumed_tail
            if saida:
                total += len(saida)
                if total > limite:
                    raise ArquivoInvalido(f"Arquivo descompactado passa de {limite} bytes")
                crc_lido = zlib.crc32(saida, crc_lido)
                # Segura um bloco: o último só sai depois de conferidos tamanho e CRC.
                if pendente:
                    yield pendente
                pendente = saida
            if descompressor.eof or (not entrada and len(saida) < TAMANHO_DO_BLOCO):
                break
    fonte.devolver(descompressor.unused_data)

    if com_descritor:
        assinatura = fonte.exatos(4)
        if assinatura != _DESCRITOR:
            fonte.devolver(assinatura)  # a assinatura do descritor é opcional
        formato = "<IQQ" if zip64 is not None else "<III"
        crc, _compactado, tamanho = struct.unpack(formato, fonte.exatos(struct.calcsize(formato)))
    if total != tamanho or crc_lido != crc:
        raise ArquivoInvalido("Tamanho ou CRC do arquivo dentro do zip não confere")
    seguinte = fonte.exatos(4)
    if seguinte == _CABECALHO_LOCAL:
        raise ArquivoInvalido("O zip tem mais de um arquivo")
    if seguinte != _DIRETORIO_CENTRAL:
        raise ArquivoInvalido("Zip sem diretório central depois do arquivo")
    if pendente:
        yield pendente


class _Fluxo(io.RawIOBase):
    """Arquivo só de leitura sobre uma sequência de blocos de bytes."""

    def __init__(self, blocos: Iterable[bytes]):
        self._blocos = iter(blocos)
        self._resto = memoryview(b"")

    def readable(self) -> bool:
        return True

    def readinto(self, destino) -> int:
        while not len(self._resto):
            bloco = next(self._blocos, None)
            if bloco is None:
                return 0
            self._resto = memoryview(bloco)
        quantidade = min(len(destino), len(self._resto))
        destino[:quantidade] = self._resto[:quantidade]
        self._resto = self._resto[quantidade:]
        return quantidade


def contar_socios(blocos: Iterable[bytes], interesse: set[str] | frozenset[str],
                  limite: int = LIMITE_DESCOMPACTADO) -> dict[str, tuple[int, str]]:
    """Número de linhas no quadro de sócios e tipo do sócio, por CNPJ básico de interesse.

    `blocos` é o zip de um arquivo de sócios, em blocos de bytes na ordem em que chegam.
    O tipo é o código da Receita (1, 2 ou 3), ou "misto" quando o CNPJ tem sócios de mais de
    um tipo. CNPJ de interesse que não aparece no arquivo fica fora do resultado. A contagem só
    é devolvida se o arquivo inteiro for lido e o CRC conferir.
    """
    if any(not _CNPJ_BASICO.fullmatch(str(cnpj)) for cnpj in interesse):
        raise ValueError("O interesse é um conjunto de CNPJs básicos de 8 dígitos")
    contagem: dict[str, tuple[int, str]] = {}
    conteudo = membro_unico(blocos, limite)
    texto = io.TextIOWrapper(io.BufferedReader(_Fluxo(conteudo)), encoding="latin-1", newline="")
    numero = 0
    try:
        for numero, celulas in enumerate(csv.reader(texto, delimiter=";", quotechar='"'), 1):
            colunas = len(celulas)
            cnpj, tipo = (celulas[0], celulas[1]) if colunas == COLUNAS_SOCIOS else ("", "")
            celulas = None  # nome e documento do sócio não passam desta linha
            if colunas == 0:
                continue
            if not (_CNPJ_BASICO.fullmatch(cnpj) and tipo in TIPOS_DE_SOCIO):
                cnpj = tipo = None
                raise ArquivoInvalido(f"Linha {numero} do arquivo de sócios fora do leiaute ({colunas} colunas)")
            if cnpj in interesse:
                quantidade, anterior = contagem.get(cnpj, (0, tipo))
                contagem[cnpj] = (quantidade + 1, anterior if anterior == tipo else TIPO_MISTO)
    except csv.Error:
        raise ArquivoInvalido(f"Linha {numero + 1} do arquivo de sócios ilegível") from None
    finally:
        texto.close()
        conteudo.close()
    return contagem


def juntar_contagens(total: dict[str, tuple[int, str]], parte: dict[str, tuple[int, str]]) -> None:
    """Soma em `total` a contagem de mais um arquivo de sócios (a Receita reparte em dez)."""
    for cnpj, (quantidade, tipo) in parte.items():
        anterior = total.get(cnpj)
        if anterior is None:
            total[cnpj] = (quantidade, tipo)
        else:
            total[cnpj] = (anterior[0] + quantidade, anterior[1] if anterior[1] == tipo else TIPO_MISTO)
