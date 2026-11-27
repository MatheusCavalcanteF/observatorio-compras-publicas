"""Leitura dos arquivos do CNPJ da Receita para o cruzamento com os fornecedores.

Por enquanto, só o arquivo de sócios, que serve para achar a sociedade limitada de um sócio só
(decisão de 27/11/2026). Ele traz nome e documento de cada sócio, e o projeto não guarda nenhum
dos dois:

- o zip é lido em fluxo, na ordem em que os bytes chegam da resposta, sem ser gravado em disco
  nem no cache;
- de cada linha só saem o CNPJ básico, o tipo do sócio e a qualificação, e só para os CNPJs de
  interesse (os dos fornecedores). As outras colunas são descartadas na mesma volta do laço;
- só conta a linha cuja qualificação é de sócio ou titular. Administrador, diretor, procurador e
  as demais qualificações da tabela são descartados. Qualificação fora da tabela deixa o CNPJ
  indeterminado, e ele é mascarado;
- mensagens de erro dizem o número da linha e a quantidade de colunas, nunca o conteúdo.

As posições das colunas seguem o leiaute da Receita e ainda não foram conferidas no arquivo real;
a conferência é o primeiro passo do download. Linha com outro número de colunas, CNPJ básico que
não tem 8 posições de 0 a 9 ou de A a Z (o CNPJ alfanumérico existe desde 31/07/2026), tipo de
sócio fora de 1, 2 e 3 ou qualificação que não tem um ou dois dígitos interrompe a leitura.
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
from investigacao.documento import cnpj_valido, normalizar_documento

# Destino dos arquivos baixados (Empresas, Simples e Naturezas), fora do Git pelo .gitignore.
# Os arquivos de sócios nunca vão para lá: são lidos direto da resposta.
PASTA_DESTINO = PASTA_DADOS / "cnpj"

# Leiaute do arquivo de sócios: CNPJ básico, tipo do sócio (1 pessoa jurídica, 2 pessoa física,
# 3 estrangeiro), nome, documento, qualificação, data de entrada, país, documento, nome e
# qualificação do representante legal, faixa etária.
COLUNAS_SOCIOS = 11
COLUNA_QUALIFICACAO = 4
TIPOS_DE_SOCIO = frozenset({"1", "2", "3"})
TIPO_MISTO = "misto"
# CNPJ cujas linhas no quadro são todas de administrador, diretor e afins: zero sócio.
SEM_SOCIO = "nenhum"
# CNPJ com uma linha de qualificação fora da tabela. Não é um tipo de sócio, e o CNPJ é mascarado.
TIPO_INDETERMINADO = "indeterminado"
LIMITE_DESCOMPACTADO = 16 * 1024 ** 3
TAMANHO_DO_BLOCO = 1024 * 1024
_CNPJ_BASICO = re.compile(r"[0-9A-Z]{8}")
_QUALIFICACAO = re.compile(r"[0-9]{1,2}")

# Tabela de qualificações do quadro de sócios, lida em 27/11/2026 pela medição 14 (68 códigos).
QUALIFICACOES_CONHECIDAS = frozenset({
    "00", "05", "08", "09", "10", "11", "12", "13", "14", "15", "16", "17", "18", "19", "20", "21",
    "22", "23", "24", "25", "26", "28", "29", "30", "31", "32", "33", "34", "35", "37", "38", "39",
    "40", "41", "42", "43", "46", "47", "48", "49", "50", "51", "52", "53", "54", "55", "56", "57",
    "58", "59", "60", "61", "62", "63", "64", "65", "66", "67", "68", "69", "70", "71", "72", "73",
    "74", "75", "78", "79",
})
# As 28 cuja descrição é de sócio ou de titular: Sócio, Sócio-Administrador, Sócio Comanditário,
# Titular Pessoa Física e afins. Ficar de fora só diminui a contagem, e contagem menor mascara mais.
QUALIFICACOES_DE_SOCIO = frozenset({
    "22", "23", "24", "25", "26", "28", "29", "30", "31", "34", "37", "38", "47", "48", "49", "52",
    "53", "55", "56", "57", "58", "65", "66", "67", "68", "74", "78", "79",
})

_CABECALHO_LOCAL = b"PK\x03\x04"
_DIRETORIO_CENTRAL = b"PK\x01\x02"
_DESCRITOR = b"PK\x07\x08"
_SEM_TAMANHO = 0xFFFFFFFF


class ArquivoInvalido(ErroDeColeta):
    """O arquivo da Receita não tem a forma esperada."""


def cnpj_basico(documento) -> str | None:
    """As 8 primeiras posições de um CNPJ válido, numérico ou alfanumérico, que identificam a
    empresa na base da Receita. Documento que não é CNPJ válido devolve None."""
    normalizado = normalizar_documento(documento)
    return normalizado[:8] if cnpj_valido(normalizado) else None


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


def _campo_zip64(extra: bytes) -> bytes | None:
    """Conteúdo do campo extra ZIP64 (id 1) do cabeçalho local, ou None quando ele não existe.

    A presença do campo, mesmo vazio, diz que o descritor de dados usa tamanhos de 8 bytes. Campo
    que declara mais bytes do que tem é recusado. Sobra de menos de 4 bytes no fim é ignorada,
    como faz o zipfile do Python.
    """
    posicao = 0
    while len(extra) - posicao >= 4:
        identificador, tamanho = struct.unpack_from("<HH", extra, posicao)
        inicio, fim = posicao + 4, posicao + 4 + tamanho
        if fim > len(extra):
            raise ArquivoInvalido("Campo extra do zip truncado")
        if identificador == 1:
            return extra[inicio:fim]
        posicao = fim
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
    zip64 = _campo_zip64(extra)
    com_descritor = bool(bits & 0x8)
    if not com_descritor and tamanho == _SEM_TAMANHO:
        # No cabeçalho local, o tamanho descompactado é o primeiro valor do campo ZIP64.
        if zip64 is None or len(zip64) < 8:
            raise ArquivoInvalido("Zip sem o tamanho do arquivo")
        tamanho = struct.unpack("<Q", zip64[:8])[0]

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


def _somar(anterior: tuple[int, str], novo: tuple[int, str]) -> tuple[int, str]:
    """Junta duas contagens do mesmo CNPJ. Indeterminado prevalece; zero sócio não muda o tipo."""
    (socios_a, tipo_a), (socios_b, tipo_b) = anterior, novo
    if TIPO_INDETERMINADO in (tipo_a, tipo_b):
        tipo = TIPO_INDETERMINADO
    elif socios_a == 0 or socios_b == 0:
        tipo = tipo_b if socios_a == 0 else tipo_a
    else:
        tipo = tipo_a if tipo_a == tipo_b else TIPO_MISTO
    return socios_a + socios_b, tipo


def _contagem_da_linha(tipo: str, qualificacao: str) -> tuple[int, str]:
    codigo = qualificacao.zfill(2)
    if codigo in QUALIFICACOES_DE_SOCIO:
        return 1, tipo
    if codigo in QUALIFICACOES_CONHECIDAS:
        return 0, SEM_SOCIO
    return 0, TIPO_INDETERMINADO


def contar_socios(blocos: Iterable[bytes], interesse: set[str] | frozenset[str],
                  limite: int = LIMITE_DESCOMPACTADO) -> dict[str, tuple[int, str]]:
    """Número de sócios e tipo do sócio, por CNPJ básico de interesse.

    `blocos` é o zip de um arquivo de sócios, em blocos de bytes na ordem em que chegam.
    Só contam as linhas de qualificação de sócio ou titular (QUALIFICACOES_DE_SOCIO). O tipo é o
    código da Receita (1, 2 ou 3) ou "misto", quando o CNPJ tem sócios de mais de um tipo. CNPJ só
    com administradores e afins sai como (0, "nenhum"); CNPJ com qualificação fora da tabela sai
    com o tipo "indeterminado". CNPJ de interesse que não aparece no arquivo fica fora do
    resultado. A contagem só é devolvida se o arquivo inteiro for lido, o CRC conferir e houver
    pelo menos uma linha.
    """
    if not isinstance(interesse, (set, frozenset)) or any(
            not (isinstance(cnpj, str) and _CNPJ_BASICO.fullmatch(cnpj)) for cnpj in interesse):
        raise ValueError("O interesse é um conjunto de CNPJs básicos de 8 posições (0-9 ou A-Z), em texto")
    contagem: dict[str, tuple[int, str]] = {}
    conteudo = membro_unico(blocos, limite)
    texto = io.TextIOWrapper(io.BufferedReader(_Fluxo(conteudo)), encoding="latin-1", newline="")
    numero = linhas = 0
    try:
        for numero, celulas in enumerate(csv.reader(texto, delimiter=";", quotechar='"'), 1):
            colunas = len(celulas)
            if colunas == COLUNAS_SOCIOS:
                cnpj, tipo, qualificacao = celulas[0], celulas[1], celulas[COLUNA_QUALIFICACAO]
            else:
                cnpj = tipo = qualificacao = ""
            celulas = None  # nome e documento do sócio não passam desta linha
            if colunas == 0:
                continue
            if not (_CNPJ_BASICO.fullmatch(cnpj) and tipo in TIPOS_DE_SOCIO and _QUALIFICACAO.fullmatch(qualificacao)):
                cnpj = tipo = qualificacao = None
                raise ArquivoInvalido(f"Linha {numero} do arquivo de sócios fora do leiaute ({colunas} colunas)")
            linhas += 1
            if cnpj in interesse:
                contagem[cnpj] = _somar(contagem.get(cnpj, (0, SEM_SOCIO)), _contagem_da_linha(tipo, qualificacao))
    except csv.Error:
        raise ArquivoInvalido(f"Linha {numero + 1} do arquivo de sócios ilegível") from None
    finally:
        texto.close()
        conteudo.close()
    if not linhas:
        raise ArquivoInvalido("Arquivo de sócios sem nenhuma linha")
    return contagem


def juntar_contagens(total: dict[str, tuple[int, str]], parte: dict[str, tuple[int, str]]) -> None:
    """Soma em `total` a contagem de mais um arquivo de sócios (a Receita reparte em dez)."""
    for cnpj, contagem in parte.items():
        total[cnpj] = _somar(total[cnpj], contagem) if cnpj in total else contagem
