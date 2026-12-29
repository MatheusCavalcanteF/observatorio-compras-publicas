"""Download dos arquivos do CNPJ da Receita para `dados/cnpj/`, fora do Git.

A Receita não publica soma de verificação. O download se confere de três jeitos: o tamanho
contra a listagem da pasta (e contra o Content-Length e o etag da resposta, quando vêm), o CRC
que o próprio zip guarda, lido em fluxo enquanto os bytes chegam, e o diretório central do zip,
que precisa ter um único arquivo, comprimido em deflate. Só depois disso o arquivo `.parcial`
ganha o nome final.

O download é idempotente: um arquivo que já está na pasta com o tamanho da listagem, e cujo
manifesto registra o mesmo etag e o mesmo tamanho, não é baixado de novo. O manifesto guarda,
para cada arquivo, nome, tamanho, etag e data da listagem, o SHA-256 calculado aqui e o tempo de
download.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import zipfile
from pathlib import Path

from investigacao.cadastro_cnpj import ArquivoInvalido, membro_unico
from investigacao.coleta import Coletor, ErroDeColeta, FalhaDeRede

# Folga exigida além do que falta baixar. O cruzamento grava só os zips (1,7 GB em 2026-11): a
# descompactação é em fluxo e não vai para o disco.
FOLGA_EM_DISCO = 5 * 1024 ** 3
# Segundos entre as tentativas de um arquivo. Crescem até 5 minutos porque as quedas da Receita vêm juntas: em 29/12/2026 foram três em
# quatro minutos no mesmo arquivo, depois de 44 downloads sem nenhuma no mesmo dia.
PAUSAS = (10, 30, 120, 300)
MAX_TENTATIVAS = len(PAUSAS) + 1
GIB = 1024 ** 3
TAMANHO_DO_BLOCO = 1024 * 1024


class EspacoInsuficiente(ErroDeColeta):
    pass


class DownloadInvalido(ErroDeColeta):
    """O arquivo baixado não confere com a listagem ou não é o zip esperado."""


class DownloadIncompleto(DownloadInvalido):
    """A conexão terminou antes do tamanho da listagem, ou a Receita estava fora do ar. Pode ser tentado de novo."""


def _gib(quantidade: int) -> str:
    return f"{quantidade / GIB:.2f} GiB"


def conferir_espaco(pasta: Path, necessario: int, folga: int = FOLGA_EM_DISCO, uso_do_disco=shutil.disk_usage) -> int:
    """Confere se cabe o download na pasta, com folga. Devolve os bytes livres; se não couber, para."""
    pasta.mkdir(parents=True, exist_ok=True)
    livre = uso_do_disco(pasta).free
    if livre < necessario + folga:
        raise EspacoInsuficiente(
            f"Espaço livre insuficiente em {pasta}: {_gib(livre)} livres; o download precisa de "
            f"{_gib(necessario)}, mais {_gib(folga)} de folga. Libere espaço e rode de novo.")
    return livre


def ler_manifesto(caminho: Path) -> dict | None:
    return json.loads(caminho.read_text(encoding="utf-8")) if caminho.is_file() else None


def gravar_manifesto(caminho: Path, manifesto: dict) -> None:
    """Grava por arquivo provisório e troca de nome: um download interrompido não corrompe o manifesto."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    provisorio = caminho.with_name(caminho.name + ".tmp")
    provisorio.write_text(json.dumps(manifesto, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    os.replace(provisorio, caminho)


# Nome de arquivo da Receita: letras, dígitos, sublinhado e hífen, terminando em .zip. Sem pasta,
# sem ponto no começo, sem dois-pontos (unidade ou fluxo alternativo no Windows).
_NOME_DE_ARQUIVO = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,60}\.zip")
# Nomes reservados do Windows, que valem mesmo com extensão.
_RESERVADOS = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                         *(f"LPT{i}" for i in range(1, 10))})


def destino_seguro(pasta: Path, nome) -> Path:
    """Caminho do arquivo dentro de `pasta`. Nome que não é um nome simples de zip, ou que sairia da
    pasta, vira DownloadInvalido: o nome vem da listagem, que é texto de fora."""
    if not isinstance(nome, str) or not _NOME_DE_ARQUIVO.fullmatch(nome) or nome[:-4].upper() in _RESERVADOS:
        raise DownloadInvalido(f"Nome de arquivo fora do padrão na listagem: {str(nome)[:80]!r}")
    destino = pasta / nome
    if destino.resolve().parent != pasta.resolve():
        raise DownloadInvalido(f"O arquivo {nome!r} ficaria fora da pasta de destino")
    return destino


def sha256_do_arquivo(caminho: Path) -> str:
    soma = hashlib.sha256()
    with caminho.open("rb") as arquivo:
        while bloco := arquivo.read(TAMANHO_DO_BLOCO):
            soma.update(bloco)
    return soma.hexdigest()


def ja_baixado(entrada: dict, registro: dict | None, pasta: Path) -> bool:
    """O arquivo da listagem já está na pasta, inteiro.

    No manifesto, o mesmo etag e tamanho da listagem; em disco, o mesmo tamanho e o SHA-256 que o
    manifesto guardou no download. Arquivo alterado, mesmo com o tamanho certo, é baixado de novo.
    """
    destino = destino_seguro(pasta, entrada["nome"])
    if not (registro is not None and registro.get("etag") == entrada["etag"] and registro.get("bytes") == entrada["bytes"]
            and registro.get("sha256") and destino.is_file() and destino.stat().st_size == entrada["bytes"]):
        return False
    return sha256_do_arquivo(destino) == registro["sha256"]


def _sem_aspas(etag: str | None) -> str | None:
    if etag is None:
        return None
    etag = etag.strip()
    if etag.startswith("W/"):
        etag = etag[2:]
    return etag.strip('"') or None


def conferir_cabecalhos(resposta, entrada: dict) -> None:
    """Status 200 e, quando vêm na resposta, Content-Length e etag iguais aos da listagem."""
    nome = entrada["nome"]
    if resposta.status == 0:
        raise DownloadIncompleto(f"{nome}: a conexão com a Receita falhou")
    if resposta.status >= 500:
        raise DownloadIncompleto(f"{nome}: a Receita respondeu {resposta.status}")
    if resposta.status != 200:
        raise DownloadInvalido(f"{nome}: a Receita respondeu {resposta.status}")
    declarado = resposta.cabecalho("content-length")
    if declarado is not None and declarado.strip() != str(entrada["bytes"]):
        raise DownloadInvalido(f"{nome}: Content-Length {declarado.strip()[:20]} difere dos {entrada['bytes']} bytes da listagem")
    etag = _sem_aspas(resposta.cabecalho("etag"))
    if etag is not None and etag != entrada["etag"]:
        raise DownloadInvalido(f"{nome}: o etag da resposta difere do da listagem; o arquivo mudou depois da listagem")


def _conferir_diretorio_central(caminho: Path, nome: str, descompactados: int) -> None:
    try:
        with zipfile.ZipFile(caminho) as arquivo:
            membros = arquivo.infolist()
    except (zipfile.BadZipFile, OSError) as erro:
        raise DownloadInvalido(f"{nome}: diretório central ilegível ({type(erro).__name__})") from None
    if len(membros) != 1:
        raise DownloadInvalido(f"{nome}: o diretório central lista {len(membros)} arquivos, não 1")
    membro = membros[0]
    if membro.compress_type != zipfile.ZIP_DEFLATED or membro.flag_bits & 0x1:
        raise DownloadInvalido(f"{nome}: o diretório central não descreve um arquivo deflate sem cifra")
    if membro.file_size != descompactados:
        raise DownloadInvalido(f"{nome}: o diretório central diz {membro.file_size} bytes descompactados, "
                               f"a leitura deu {descompactados}")


def _ate_o_tamanho(resposta, entrada: dict, ao_passar=None):
    """Os blocos da resposta, parando se ela passar do tamanho da listagem."""
    gravados = 0
    for bloco in resposta.blocos:
        gravados += len(bloco)
        if gravados > entrada["bytes"]:
            raise DownloadInvalido(f"{entrada['nome']}: a resposta passa dos {entrada['bytes']} bytes da listagem")
        if ao_passar is not None:
            ao_passar(bloco)
        yield bloco


def _consumir(resposta, entrada: dict, fonte, leitor):
    """Passa o zip ao leitor e lê o resto da resposta. Separa resposta cortada de zip errado.

    O CRC é conferido antes do diretório central chegar, e um erro de leiaute pode vir antes do
    fim: só depois de ler o resto dá para saber se a resposta veio cortada.
    """
    try:
        resultado = leitor(fonte)
    except ArquivoInvalido as erro:
        for _ in fonte:
            pass
        if resposta.bytes_lidos < entrada["bytes"]:
            raise DownloadIncompleto(f"{entrada['nome']}: a conexão terminou em {resposta.bytes_lidos} "
                                     f"de {entrada['bytes']} bytes") from None
        raise DownloadInvalido(f"{entrada['nome']}: {erro}") from None
    for _ in fonte:  # o resto do zip: o diretório central
        pass
    if resposta.bytes_lidos != entrada["bytes"]:
        raise DownloadIncompleto(f"{entrada['nome']}: chegaram {resposta.bytes_lidos} de {entrada['bytes']} bytes")
    return resultado


def _descompactar(blocos) -> int:
    """Bytes descompactados do único arquivo do zip; deflate, tamanho e CRC conferidos no caminho."""
    return sum(len(parte) for parte in membro_unico(blocos))


def _baixar_uma_vez(coletor: Coletor, url: str, entrada: dict, parcial: Path, relogio) -> dict:
    nome = entrada["nome"]
    soma = hashlib.sha256()
    inicio = relogio()
    with coletor.fluxo(url) as resposta:
        conferir_cabecalhos(resposta, entrada)
        with parcial.open("wb") as saida:
            def gravar(bloco):
                saida.write(bloco)
                soma.update(bloco)

            descompactados = _consumir(resposta, entrada, _ate_o_tamanho(resposta, entrada, gravar), _descompactar)
        baixado_em = resposta.coletado_em
    _conferir_diretorio_central(parcial, nome, descompactados)
    return {"nome": nome, "bytes": entrada["bytes"], "etag": entrada["etag"], "modificado_em": entrada.get("modificado_em"),
            "sha256": soma.hexdigest(), "bytes_descompactados": descompactados, "baixado_em": baixado_em,
            "segundos": round(relogio() - inicio, 1)}


def baixar_arquivo(coletor: Coletor, url: str, entrada: dict, pasta: Path, relogio=time.perf_counter) -> dict:
    """Baixa um zip da listagem para `pasta`, passando por `<nome>.parcial`, e devolve o registro do manifesto.

    `entrada` é uma linha da listagem da pasta (nome, bytes, etag, modificado_em). Queda de conexão,
    resposta mais curta que a listagem e erro 5xx têm até MAX_TENTATIVAS, com as PAUSAS entre elas e
    todas contadas no teto. Qualquer outra divergência para na hora. O nome final só aparece depois das conferências.
    """
    nome = entrada["nome"]
    destino = destino_seguro(pasta, nome)
    if not entrada.get("bytes") or not entrada.get("etag"):
        raise DownloadInvalido(f"{nome}: a listagem não traz tamanho e etag")
    pasta.mkdir(parents=True, exist_ok=True)
    parcial = pasta / f"{nome}.parcial"
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        parcial.unlink(missing_ok=True)
        try:
            registro = _baixar_uma_vez(coletor, url, entrada, parcial, relogio)
        except (FalhaDeRede, DownloadIncompleto):
            parcial.unlink(missing_ok=True)
            if tentativa == MAX_TENTATIVAS:
                raise
            coletor.dormir(PAUSAS[tentativa - 1])
            continue
        except BaseException:
            parcial.unlink(missing_ok=True)
            raise
        os.replace(parcial, destino)
        return {**registro, "tentativas": tentativa}
    raise AssertionError("inalcançável")


def ler_sem_gravar(coletor: Coletor, url: str, entrada: dict, leitor, relogio=time.perf_counter):
    """Lê um zip da listagem direto da resposta, sem gravar em disco nem no cache.

    `leitor` recebe os blocos do zip e devolve o resultado da leitura (por exemplo,
    `contar_socios`). Valem as conferências do download: status, Content-Length, etag, tamanho da
    listagem e CRC. Queda de conexão, resposta cortada e erro 5xx têm até MAX_TENTATIVAS,
    e o leitor recomeça do zero a cada uma. Devolve (resultado, registro com nome, bytes, segundos e tentativas).
    """
    if not entrada.get("bytes") or not entrada.get("etag"):
        raise DownloadInvalido(f"{entrada['nome']}: a listagem não traz tamanho e etag")
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        inicio = relogio()
        try:
            with coletor.fluxo(url) as resposta:
                conferir_cabecalhos(resposta, entrada)
                resultado = _consumir(resposta, entrada, _ate_o_tamanho(resposta, entrada), leitor)
                lido_em = resposta.coletado_em
        except (FalhaDeRede, DownloadIncompleto):
            if tentativa == MAX_TENTATIVAS:
                raise
            coletor.dormir(PAUSAS[tentativa - 1])
            continue
        return resultado, {"nome": entrada["nome"], "bytes": entrada["bytes"], "etag": entrada["etag"],
                           "lido_em": lido_em, "segundos": round(relogio() - inicio, 1), "tentativas": tentativa}
    raise AssertionError("inalcançável")
