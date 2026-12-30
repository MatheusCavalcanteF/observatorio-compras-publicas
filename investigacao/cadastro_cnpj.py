"""Leitura dos arquivos do CNPJ da Receita para o cruzamento com os fornecedores.

Três arquivos entram no cruzamento. De Empresas sai a natureza jurídica de cada CNPJ básico; do
Simples, a opção pelo MEI; de Sócios, o número e o tipo de sócio. Os três trazem nome de pessoa
(razão social de empresário individual, nome de sócio), e nenhum nome sai da leitura: de cada
linha só saem as colunas de código, e o resto é descartado na mesma volta do laço. Cada leitura
pode encher um `Perfil`, com contagens de forma (bytes, codificação, valores de campos de código),
nunca com texto.

O arquivo de sócios serve para achar a sociedade limitada de um sócio só (decisão de 27/11/2026).
Ele traz nome e documento de cada sócio, e o projeto não guarda nenhum dos dois:

- o zip é lido em fluxo, na ordem em que os bytes chegam da resposta, sem ser gravado em disco
  nem no cache;
- de cada linha só saem o CNPJ básico, o tipo do sócio e a qualificação, e só para os CNPJs de
  interesse (os dos fornecedores). As outras colunas são descartadas na mesma volta do laço;
- a mesma pessoa em mais de uma linha da mesma empresa conta uma vez. Para isso, o nome e o
  documento viram um resumo de 8 bytes com chave sorteada (`SociosVistos`), que só existe na
  memória e só enquanto os arquivos são lidos;
- só conta a linha cuja qualificação é de sócio ou titular. Administrador, diretor, procurador e
  as demais qualificações da tabela são descartados. Qualificação fora da tabela deixa o CNPJ
  indeterminado, e ele é mascarado;
- mensagens de erro dizem o número da linha e a quantidade de colunas, nunca o conteúdo.

Uma exceção, da decisão de 28/11/2026: `razoes_sociais` devolve a razão social do cadastro, só
para os CNPJs básicos que quem chama passa, e quem chama passa só fornecedores que a regra de
mascaramento já exibe. O texto fica na memória e não é gravado nem impresso.

As posições das colunas seguem o leiaute da Receita; a medição 15 as confere nos arquivos de
2026-11. Linha com outro número de colunas ou com um campo usado fora do formato interrompe a
leitura: CNPJ básico que não tem 8 posições de 0 a 9 ou de A a Z (o CNPJ alfanumérico existe
desde 31/07/2026), natureza jurídica que não tem 4 dígitos, opção pelo MEI fora de S, N e vazio,
tipo de sócio fora de 1, 2 e 3 ou qualificação que não tem um ou dois dígitos.
"""
from __future__ import annotations

import codecs
import contextlib
import csv
import hashlib
import io
import re
import secrets
import struct
import zlib
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from investigacao.coleta import ErroDeColeta
from investigacao.comum import PASTA_DADOS
from investigacao.documento import cnpj_valido, normalizar_documento
from investigacao.texto import sem_acentos

# Destino dos arquivos baixados (Empresas, Simples e Naturezas), fora do Git pelo .gitignore.
# Os arquivos de sócios nunca vão para lá: são lidos direto da resposta.
PASTA_DESTINO = PASTA_DADOS / "cnpj"

# Leiaute do arquivo de sócios: CNPJ básico, tipo do sócio (1 pessoa jurídica, 2 pessoa física,
# 3 estrangeiro), nome, documento, qualificação, data de entrada, país, documento, nome e
# qualificação do representante legal, faixa etária.
COLUNAS_SOCIOS = 11
COLUNA_NOME_DO_SOCIO = 2
COLUNA_DOCUMENTO_DO_SOCIO = 3
COLUNA_QUALIFICACAO = 4
TIPOS_DE_SOCIO = frozenset({"1", "2", "3"})
TIPO_MISTO = "misto"
# CNPJ cujas linhas no quadro são todas de administrador, diretor e afins: zero sócio.
SEM_SOCIO = "nenhum"
# CNPJ com uma linha de qualificação fora da tabela. Não é um tipo de sócio, e o CNPJ é mascarado.
TIPO_INDETERMINADO = "indeterminado"
LIMITE_DESCOMPACTADO = 16 * 1024 ** 3
# Teto de uma linha do CSV, contadas as quebras entre aspas. Uma linha normal tem centenas de bytes.
LIMITE_DA_LINHA = 1_000_000
TAMANHO_DO_BLOCO = 1024 * 1024
_CNPJ_BASICO = re.compile(r"[0-9A-Z]{8}")
_QUALIFICACAO = re.compile(r"[0-9]{1,2}")
_NATUREZA = re.compile(r"[0-9]{4}")
_DATA = re.compile(r"[0-9]{8}")
_CAPITAL = re.compile(r"[0-9]+,[0-9]{2}")

# Leiaute de Empresas: CNPJ básico, razão social, natureza jurídica, qualificação do responsável,
# capital social, porte e ente federativo responsável (só para órgão público).
COLUNAS_EMPRESAS = 7
COLUNA_NATUREZA = 2
# Leiaute do Simples: CNPJ básico, opção pelo Simples, data de opção, data de exclusão, opção pelo
# MEI, data de opção pelo MEI e data de exclusão do MEI.
COLUNAS_SIMPLES = 7
COLUNA_OPCAO_MEI = 4
OPCOES = frozenset({"S", "N", ""})
# Quantos CNPJs básicos distintos podem se repetir no arquivo de empresas de um mês antes de a
# leitura parar. Em 2026-11 foi um só (medição 15).
TETO_DE_REPETIDOS = 100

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


@dataclass
class Perfil:
    """Forma de um ou mais arquivos do mesmo grupo, só em contagens. Nenhum texto de célula entra aqui.

    `campos` conta, para cada campo de código (natureza, opção pelo MEI, tipo de sócio...), quantas
    linhas trazem cada valor; campos livres entram só pela forma ("8 dígitos", "vazio", "outro").
    `basicos_com_letra` guarda os CNPJs básicos alfanuméricos para contar os distintos; só o
    tamanho do conjunto sai do script.
    """
    bytes: int = 0
    bytes_fora_do_ascii: int = 0
    bytes_de_controle_c1: int = 0
    bytes_nulos: int = 0
    valido_em_utf8: bool = True
    linhas: int = 0
    linhas_com_letra_no_cnpj_basico: int = 0
    basicos_com_letra: set = field(default_factory=set)
    campos: dict = field(default_factory=dict)

    def contar(self, campo: str, valor: str) -> None:
        self.campos.setdefault(campo, Counter())[valor] += 1

    def somar(self, outro: Perfil) -> None:
        """Junta o perfil de mais um arquivo do mesmo grupo."""
        for nome in ("bytes", "bytes_fora_do_ascii", "bytes_de_controle_c1", "bytes_nulos", "linhas",
                     "linhas_com_letra_no_cnpj_basico"):
            setattr(self, nome, getattr(self, nome) + getattr(outro, nome))
        self.valido_em_utf8 = self.valido_em_utf8 and outro.valido_em_utf8
        self.basicos_com_letra |= outro.basicos_com_letra
        for campo, contagem in outro.campos.items():
            self.campos.setdefault(campo, Counter()).update(contagem)

    def resumo(self) -> dict:
        """O perfil pronto para gravar: contagens e o número de CNPJs básicos com letra, sem nenhum deles."""
        return {"bytes_descompactados": self.bytes, "bytes_fora_do_ascii": self.bytes_fora_do_ascii,
                "bytes_de_controle_c1": self.bytes_de_controle_c1, "bytes_nulos": self.bytes_nulos,
                "valido_em_utf8": self.valido_em_utf8, "linhas": self.linhas,
                "linhas_com_letra_no_cnpj_basico": self.linhas_com_letra_no_cnpj_basico,
                "cnpjs_basicos_distintos_com_letra": len(self.basicos_com_letra),
                "campos": {campo: dict(sorted(contagem.items())) for campo, contagem in sorted(self.campos.items())}}


class Vistos:
    """CNPJs básicos já lidos num grupo de arquivos, para achar chave repetida sem guardar 60 milhões
    de textos: um bit por número de 8 dígitos (12,5 MB) e um conjunto para os alfanuméricos.

    Mais de `teto_de_repetidos` CNPJs básicos distintos repetidos para a leitura: aí o arquivo
    provavelmente está quebrado (decisão de 28/11/2026). None desliga o teto.
    """

    def __init__(self, teto_de_repetidos: int | None = TETO_DE_REPETIDOS, rotulo: str = "no grupo de arquivos"):
        if teto_de_repetidos is not None and (not isinstance(teto_de_repetidos, int)
                                              or isinstance(teto_de_repetidos, bool) or teto_de_repetidos < 0):
            raise ValueError("O teto de repetidos é um inteiro não negativo ou None")
        self._bits = bytearray(10 ** 8 // 8)
        self._alfanumericos: set[str] = set()
        self.teto_de_repetidos = teto_de_repetidos
        self.rotulo = rotulo
        self.repetidos = 0
        # Só os repetidos, para mascarar e para achar as linhas deles numa segunda leitura. Nunca impresso.
        self.basicos_repetidos: set[str] = set()

    def marcar(self, cnpj: str) -> bool:
        """Marca o CNPJ básico como lido; devolve True se ele já tinha aparecido."""
        if cnpj.isdigit():
            numero = int(cnpj)
            posicao, bit = numero >> 3, 1 << (numero & 7)
            repetido = bool(self._bits[posicao] & bit)
            self._bits[posicao] |= bit
        else:
            repetido = cnpj in self._alfanumericos
            self._alfanumericos.add(cnpj)
        self.repetidos += repetido
        if repetido:
            self.basicos_repetidos.add(cnpj)
            if self.teto_de_repetidos is not None and len(self.basicos_repetidos) > self.teto_de_repetidos:
                raise ArquivoInvalido(
                    f"Mais de {self.teto_de_repetidos} CNPJs básicos repetidos {self.rotulo}: o arquivo "
                    "provavelmente está quebrado. Confira o download antes de mudar o teto.")
        return repetido


_ASCII = bytes(range(0x80))
_FORA_DE_C1 = bytes(range(0x80)) + bytes(range(0xA0, 0x100))


def _medir_bytes(conteudo: Iterable[bytes], perfil: Perfil) -> Iterator[bytes]:
    """Passa os blocos adiante e conta bytes fora do ASCII, de controle C1 (0x80 a 0x9F) e nulos.

    Também testa se o conteúdo inteiro é UTF-8 válido. Em latin-1 todo byte é um caractere, então
    a codificação só se confere pela forma: texto com acento que não é UTF-8 válido é de um byte
    por caractere; bytes C1 indicariam cp1252, não latin-1.
    """
    decodificador = codecs.getincrementaldecoder("utf-8")()
    for bloco in conteudo:
        perfil.bytes += len(bloco)
        perfil.bytes_fora_do_ascii += len(bloco.translate(None, _ASCII))
        perfil.bytes_de_controle_c1 += len(bloco.translate(None, _FORA_DE_C1))
        perfil.bytes_nulos += bloco.count(0)
        if perfil.valido_em_utf8:
            try:
                decodificador.decode(bloco)
            except UnicodeDecodeError:
                perfil.valido_em_utf8 = False
        yield bloco
    if perfil.valido_em_utf8:
        try:
            decodificador.decode(b"", final=True)
        except UnicodeDecodeError:
            perfil.valido_em_utf8 = False


def _linhas(blocos: Iterable[bytes], rotulo: str, colunas: int, limite: int,
            perfil: Perfil | None) -> Iterator[tuple[int, list[str]]]:
    """Linhas não vazias do CSV dentro do zip, com o número de cada uma.

    `rotulo` completa as mensagens ("do arquivo de sócios", "de Empresas3.zip"). Linha com outro
    número de colunas, CSV ilegível ou linha acima de LIMITE_DA_LINHA vira ArquivoInvalido com o
    número da linha, nunca com o texto. O teto vale durante a leitura: a linha não chega inteira à memória.
    """
    conteudo = membro_unico(blocos, limite)
    medido = _medir_bytes(conteudo, perfil) if perfil is not None else conteudo
    texto = io.TextIOWrapper(io.BufferedReader(_Fluxo(medido)), encoding="latin-1", newline="")
    numero = lido = 0  # `lido` é o tamanho da linha do CSV em leitura; em latin-1, um caractere é um byte

    def com_teto() -> Iterator[str]:
        nonlocal lido
        teto = LIMITE_DA_LINHA
        while pedaco := texto.readline(teto + 1):
            lido += len(pedaco)
            if lido > teto:
                pedaco = None
                raise ArquivoInvalido(f"Linha {numero + 1} {rotulo} passa de {teto} bytes")
            yield pedaco

    try:
        for numero, celulas in enumerate(csv.reader(com_teto(), delimiter=";", quotechar='"'), 1):
            lido = 0
            quantidade = len(celulas)
            if quantidade == 0:
                continue
            if quantidade != colunas:
                celulas = None
                raise ArquivoInvalido(f"Linha {numero} {rotulo} fora do leiaute ({quantidade} colunas)")
            if perfil is not None:
                perfil.linhas += 1
            yield numero, celulas
    except csv.Error:
        raise ArquivoInvalido(f"Linha {numero + 1} {rotulo} ilegível") from None
    finally:
        texto.close()
        conteudo.close()


def _conferir_cnpj(cnpj: str, numero: int, rotulo: str, colunas: int, perfil: Perfil | None) -> None:
    if not _CNPJ_BASICO.fullmatch(cnpj):
        raise ArquivoInvalido(f"Linha {numero} {rotulo} fora do leiaute ({colunas} colunas): CNPJ básico fora do formato")
    if perfil is not None and not cnpj.isdigit():
        perfil.linhas_com_letra_no_cnpj_basico += 1
        perfil.basicos_com_letra.add(cnpj)


def _forma(valor: str, padrao: re.Pattern) -> str:
    if not valor:
        return "vazio"
    return "no formato" if padrao.fullmatch(valor) else "outro"


def _guardar(resultado: dict, cnpj: str, valor, numero: int, rotulo: str, tolerados=frozenset()) -> None:
    """Guarda o valor de um CNPJ de interesse. O mesmo CNPJ com outro valor no mesmo arquivo para a
    leitura, a não ser que ele esteja em `tolerados`: aí fica o primeiro valor, e quem chama mascara."""
    if resultado.get(cnpj, valor) != valor:
        if cnpj in tolerados:
            return
        raise ArquivoInvalido(f"Linha {numero} {rotulo}: CNPJ básico repetido com outro valor")
    resultado[cnpj] = valor


def _conferir_interesse(interesse) -> None:
    if not isinstance(interesse, (set, frozenset)) or any(
            not (isinstance(cnpj, str) and _CNPJ_BASICO.fullmatch(cnpj)) for cnpj in interesse):
        raise ValueError("O interesse é um conjunto de CNPJs básicos de 8 posições (0-9 ou A-Z), em texto")


def ler_empresas(blocos: Iterable[bytes], interesse: set[str] | frozenset[str], nome: str = "Empresas",
                 limite: int = LIMITE_DESCOMPACTADO, perfil: Perfil | None = None,
                 vistos: Vistos | None = None) -> dict[str, str]:
    """Natureza jurídica (4 dígitos) por CNPJ básico de interesse, de um arquivo Empresas*.zip.

    A razão social não sai da linha. Natureza fora de 4 dígitos interrompe a leitura; natureza
    fora da tabela não, porque é uma decisão do mascaramento. `vistos` acumula os CNPJs lidos nos
    dez arquivos, para contar chave repetida. Com `vistos`, um CNPJ repetido com outra natureza não
    para a leitura: fica em `vistos.basicos_repetidos`, e quem chama o mascara como sem
    confirmação (decisão de 28/11/2026). Sem `vistos`, a repetição com outro valor para.
    """
    _conferir_interesse(interesse)
    rotulo = f"de {nome}"
    resultado: dict[str, str] = {}
    lidas = 0
    with contextlib.closing(_linhas(blocos, rotulo, COLUNAS_EMPRESAS, limite, perfil)) as linhas:
        for numero, celulas in linhas:
            lidas += 1
            cnpj, natureza = celulas[0], celulas[COLUNA_NATUREZA]
            qualificacao, capital, porte, ente = celulas[3], celulas[4], celulas[5], celulas[6]
            celulas = None  # a razão social não passa desta linha
            _conferir_cnpj(cnpj, numero, rotulo, COLUNAS_EMPRESAS, perfil)
            if not _NATUREZA.fullmatch(natureza):
                raise ArquivoInvalido(f"Linha {numero} {rotulo} fora do leiaute ({COLUNAS_EMPRESAS} colunas): "
                                      "natureza jurídica sem 4 dígitos")
            if perfil is not None:
                perfil.contar("natureza_juridica", natureza)
                perfil.contar("qualificacao_do_responsavel",
                              qualificacao if _QUALIFICACAO.fullmatch(qualificacao) else _forma(qualificacao, _QUALIFICACAO))
                perfil.contar("capital_social", _forma(capital, _CAPITAL))
                perfil.contar("porte", porte if porte in ("", "00", "01", "03", "05") else "outro")
                perfil.contar("ente_federativo", "vazio" if not ente else "preenchido")
            if vistos is not None:
                vistos.marcar(cnpj)
            if cnpj in interesse:
                _guardar(resultado, cnpj, natureza, numero, rotulo,
                         vistos.basicos_repetidos if vistos is not None else frozenset())
    if not lidas:
        raise ArquivoInvalido(f"{nome} sem nenhuma linha")
    return resultado


def linhas_dos_cnpjs(blocos: Iterable[bytes], basicos: set[str] | frozenset[str], nome: str, colunas: int,
                     limite: int = LIMITE_DESCOMPACTADO) -> list[dict]:
    """Onde aparecem os CNPJs básicos dados e uma impressão de cada coluna, para comparar repetidos.

    Cada achado traz o CNPJ básico, o número da linha e o SHA-256 de cada coluna. As impressões
    só servem para dizer quais colunas mudam entre duas linhas; o texto não sai daqui, e quem
    chama não deve gravar nem o CNPJ nem as impressões.
    """
    _conferir_interesse(basicos)
    achados = []
    with contextlib.closing(_linhas(blocos, f"de {nome}", colunas, limite, None)) as linhas:
        for numero, celulas in linhas:
            if celulas[0] in basicos:
                achados.append({"cnpj": celulas[0], "linha": numero,
                                "impressoes": [hashlib.sha256(c.encode("utf-8")).hexdigest() for c in celulas]})
            celulas = None
    return achados


COLUNA_RAZAO_SOCIAL = 1


def razoes_sociais(blocos: Iterable[bytes], basicos: set[str] | frozenset[str], nome: str = "Empresas",
                   limite: int = LIMITE_DESCOMPACTADO, repetidas: dict[str, set[str]] | None = None) -> dict[str, str]:
    """Razão social de cada CNPJ básico dado, de um arquivo Empresas*.zip, sem espaços nas pontas.

    Só para fornecedores que a regra de mascaramento já exibe (decisão de 28/11/2026: com mais de
    uma razão social na compra, o site mostra a do cadastro). Quem chama guarda o texto só na
    memória. CNPJ básico dado que aparece duas vezes no arquivo para a leitura, sem dizer qual. Quem
    precisa de todas as razões sociais dele, para conferir que nenhuma saiu, passa `repetidas`: as
    que vêm depois da primeira vão para esse dicionário, e a leitura continua.
    """
    _conferir_interesse(basicos)
    rotulo = f"de {nome}"
    resultado: dict[str, str] = {}
    with contextlib.closing(_linhas(blocos, rotulo, COLUNAS_EMPRESAS, limite, None)) as linhas:
        for numero, celulas in linhas:
            cnpj = celulas[0]
            if cnpj in basicos:
                razao_social = celulas[COLUNA_RAZAO_SOCIAL].strip()
                if cnpj not in resultado:
                    resultado[cnpj] = razao_social
                elif repetidas is None:
                    raise ArquivoInvalido(f"Linha {numero} {rotulo}: CNPJ básico pedido aparece duas vezes")
                else:
                    repetidas.setdefault(cnpj, set()).add(razao_social)
            celulas = None
    return resultado


def ler_simples(blocos: Iterable[bytes], interesse: set[str] | frozenset[str], nome: str = "Simples",
                limite: int = LIMITE_DESCOMPACTADO, perfil: Perfil | None = None,
                vistos: Vistos | None = None) -> dict[str, str]:
    """Opção pelo MEI ("S", "N" ou vazio) por CNPJ básico de interesse, do arquivo Simples.zip.

    Opção pelo MEI fora de S, N e vazio interrompe a leitura. CNPJ que não aparece no arquivo
    nunca optou pelo Simples nem pelo MEI e fica fora do resultado.
    """
    _conferir_interesse(interesse)
    rotulo = f"de {nome}"
    resultado: dict[str, str] = {}
    lidas = 0
    with contextlib.closing(_linhas(blocos, rotulo, COLUNAS_SIMPLES, limite, perfil)) as linhas:
        for numero, celulas in linhas:
            lidas += 1
            cnpj, opcao_simples, opcao_mei = celulas[0], celulas[1], celulas[COLUNA_OPCAO_MEI]
            datas = (celulas[2], celulas[3], celulas[5], celulas[6])
            celulas = None
            _conferir_cnpj(cnpj, numero, rotulo, COLUNAS_SIMPLES, perfil)
            if opcao_mei not in OPCOES:
                raise ArquivoInvalido(f"Linha {numero} {rotulo} fora do leiaute ({COLUNAS_SIMPLES} colunas): "
                                      "opção pelo MEI fora de S, N e vazio")
            if perfil is not None:
                perfil.contar("opcao_pelo_simples", opcao_simples if opcao_simples in OPCOES else "outro")
                perfil.contar("opcao_pelo_mei", opcao_mei)
                for campo, data in zip(("data_de_opcao_pelo_simples", "data_de_exclusao_do_simples",
                                        "data_de_opcao_pelo_mei", "data_de_exclusao_do_mei"), datas):
                    perfil.contar(campo, "00000000" if data == "00000000" else _forma(data, _DATA))
            if vistos is not None:
                vistos.marcar(cnpj)
            if cnpj in interesse:
                _guardar(resultado, cnpj, opcao_mei, numero, rotulo)
    if not lidas:
        raise ArquivoInvalido(f"{nome} sem nenhuma linha")
    return resultado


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


_SEPARADORES = re.compile(r"[\W_]+")


def _comparavel(valor: str) -> str:
    """Só letras e algarismos, sem acento e em maiúsculas: a fonte varia caixa, espaço e pontuação."""
    return _SEPARADORES.sub("", sem_acentos(valor).upper())


class SociosVistos:
    """Sócios já contados de cada empresa, para a mesma pessoa não contar duas vezes.

    Guarda só um resumo de 8 bytes por sócio, com uma chave sorteada que some junto com o objeto:
    sem ela, o resumo não serve para procurar nome nem documento. Nada disso é gravado nem impresso. São a mesma pessoa as linhas da mesma empresa com o mesmo tipo, nome e documento, sem
    contar acento, caixa, espaço e pontuação. Linhas sem nome e sem documento contam uma vez só por
    empresa e tipo: não provam que há dois sócios, e contagem menor mascara mais.
    """

    def __init__(self):
        self._chave = secrets.token_bytes(16)
        self._resumos: set[bytes] = set()

    def copia(self) -> SociosVistos:
        """Outro conjunto com a mesma chave. Uma leitura que pode recomeçar do zero marca a cópia, e
        quem chama só fica com ela quando o arquivo termina."""
        nova = SociosVistos()
        nova._chave, nova._resumos = self._chave, set(self._resumos)
        return nova

    def resumo(self, cnpj: str, tipo: str, nome: str, documento: str) -> bytes:
        texto = "\0".join((cnpj, tipo, _comparavel(nome), _comparavel(documento)))
        return hashlib.blake2b(texto.encode("utf-8"), digest_size=8, key=self._chave).digest()

    def marcar(self, resumo: bytes) -> bool:
        """Marca o sócio como contado; devolve True se ele já tinha aparecido."""
        if resumo in self._resumos:
            return True
        self._resumos.add(resumo)
        return False


def contar_socios(blocos: Iterable[bytes], interesse: set[str] | frozenset[str],
                  limite: int = LIMITE_DESCOMPACTADO, perfil: Perfil | None = None,
                  vistos: SociosVistos | None = None) -> dict[str, tuple[int, str]]:
    """Número de sócios e tipo do sócio, por CNPJ básico de interesse.

    `blocos` é o zip de um arquivo de sócios, em blocos de bytes na ordem em que chegam.
    Só contam as linhas de qualificação de sócio ou titular (QUALIFICACOES_DE_SOCIO). O tipo é o
    código da Receita (1, 2 ou 3) ou "misto", quando o CNPJ tem sócios de mais de um tipo. CNPJ só
    com administradores e afins sai como (0, "nenhum"); CNPJ com qualificação fora da tabela sai
    com o tipo "indeterminado". CNPJ de interesse que não aparece no arquivo fica fora do
    resultado. A contagem só é devolvida se o arquivo inteiro for lido, o CRC conferir e houver
    pelo menos uma linha. `perfil` recebe a forma do arquivo inteiro: tipos, qualificações fora da
    tabela e CNPJs básicos com letra, em contagens.

    A mesma pessoa em mais de uma linha da empresa conta um sócio, ainda que com outra qualificação.
    `vistos` leva essa conta de um arquivo para o outro: o sócio já contado num arquivo anterior não
    entra de novo, e a soma de `juntar_contagens` continua certa. Sem ele, vale só este arquivo.
    """
    _conferir_interesse(interesse)
    vistos = SociosVistos() if vistos is None else vistos
    contagem: dict[str, tuple[int, str]] = {}
    rotulo = "do arquivo de sócios"
    linhas = 0
    with contextlib.closing(_linhas(blocos, rotulo, COLUNAS_SOCIOS, limite, perfil)) as leitor:
        for numero, celulas in leitor:
            cnpj, tipo, qualificacao = celulas[0], celulas[1], celulas[COLUNA_QUALIFICACAO]
            resumo = (vistos.resumo(cnpj, tipo, celulas[COLUNA_NOME_DO_SOCIO], celulas[COLUNA_DOCUMENTO_DO_SOCIO])
                      if cnpj in interesse else None)
            celulas = None  # nome e documento do sócio não passam desta linha
            _conferir_cnpj(cnpj, numero, rotulo, COLUNAS_SOCIOS, perfil)
            if tipo not in TIPOS_DE_SOCIO:
                raise ArquivoInvalido(f"Linha {numero} {rotulo} fora do leiaute ({COLUNAS_SOCIOS} colunas): "
                                      "tipo de sócio fora de 1, 2 e 3")
            if not _QUALIFICACAO.fullmatch(qualificacao):
                raise ArquivoInvalido(f"Linha {numero} {rotulo} fora do leiaute ({COLUNAS_SOCIOS} colunas): "
                                      "qualificação sem um ou dois dígitos")
            linhas += 1
            if perfil is not None:
                codigo = qualificacao.zfill(2)
                perfil.contar("tipo_de_socio", tipo)
                perfil.contar("qualificacao", codigo if codigo in QUALIFICACOES_CONHECIDAS else "fora da tabela")
                if codigo not in QUALIFICACOES_CONHECIDAS:
                    perfil.contar("qualificacao_fora_da_tabela", codigo)
            if resumo is not None:
                da_linha = _contagem_da_linha(tipo, qualificacao)
                if da_linha[0] and vistos.marcar(resumo):
                    da_linha = (0, SEM_SOCIO)
                contagem[cnpj] = _somar(contagem.get(cnpj, (0, SEM_SOCIO)), da_linha)
    if not linhas:
        raise ArquivoInvalido("Arquivo de sócios sem nenhuma linha")
    return contagem


def juntar_contagens(total: dict[str, tuple[int, str]], parte: dict[str, tuple[int, str]]) -> None:
    """Soma em `total` a contagem de mais um arquivo de sócios (a Receita reparte em dez).

    Para a mesma pessoa em dois arquivos contar uma vez, as contagens vêm de `contar_socios` com o mesmo `vistos`."""
    for cnpj, contagem in parte.items():
        total[cnpj] = _somar(total[cnpj], contagem) if cnpj in total else contagem
