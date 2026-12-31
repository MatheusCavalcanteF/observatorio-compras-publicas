"""Download dos arquivos do CNPJ da Receita para `dados/cnpj/`, fora do Git.

A Receita não publica soma de verificação. O download se confere de três jeitos: o tamanho
contra a listagem da pasta (e contra o Content-Length e o etag da resposta, quando vêm), o CRC
que o próprio zip guarda, e o diretório central do zip, que precisa ter um único arquivo,
comprimido em deflate. A conferência é do arquivo inteiro, do primeiro ao último byte, e só depois
dela o arquivo `.parcial` ganha o nome final.

Conexão que cai no meio continua do byte em que parou, com Range: a Receita às vezes corta todas as
respostas no mesmo ponto, e recomeçar do zero nunca passaria dele. A continuação só vale com o etag
da listagem, que precisa ser forte, e com o trecho exato no Content-Range. Etag fraco (`W/"..."`) diz que o
conteúdo equivale, não que os bytes são os mesmos: com ele, o arquivo que cai recomeça do byte 0. Ao lado do
`.parcial` fica um `.parcial.etag`, com o etag e o tamanho da versão, para uma execução seguinte saber se pode
continuar o que a anterior deixou.
A leitura sem gravar continua do mesmo jeito, só na memória.

O download é idempotente: um arquivo que já está na pasta com o tamanho da listagem, e cujo
manifesto registra o mesmo etag e o mesmo tamanho, não é baixado de novo. O manifesto guarda,
para cada arquivo, nome, tamanho, etag e data da listagem, o SHA-256 calculado aqui e o tempo de
download.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

from investigacao.cadastro_cnpj import ArquivoInvalido, membro_unico
from investigacao.coleta import Coletor, ErroDeColeta, FalhaDeRede, RespostaEmFluxo

# Folga exigida além do que falta baixar. O cruzamento grava só os zips (1,7 GB em 2026-11): a
# descompactação é em fluxo e não vai para o disco.
FOLGA_EM_DISCO = 5 * 1024 ** 3
# Segundos entre as tentativas seguidas que não avançam no arquivo. Crescem até 5 minutos porque as quedas da Receita vêm juntas: em
# 29/12/2026 foram três em quatro minutos no mesmo arquivo, depois de 44 downloads sem nenhuma no mesmo dia.
PAUSAS = (10, 30, 120, 300)
MAX_TENTATIVAS = len(PAUSAS) + 1
# Segundos até continuar um arquivo que avançou antes de a conexão cair. No mesmo dia, a Receita cortou Empresas0.zip, de 554 MiB, em
# cerca de 53,5 MB em 15 respostas seguidas: nesse passo ele vem em 11 pedaços.
PAUSA_CONTINUACAO = 2
# Quedas com avanço que um arquivo aguenta numa execução. É o que para um servidor que mande um byte por conexão.
MAX_SEGMENTOS = 30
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
    try:
        provisorio.write_text(json.dumps(manifesto, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        os.replace(provisorio, caminho)
    finally:
        provisorio.unlink(missing_ok=True)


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


def normalizar_etag(cabecalho: str | None) -> str | None:
    """O etag como veio na resposta ou na listagem: `abc` para o forte e `W/"abc"` para o fraco.

    Só aqui o W/ do começo basta para ser fraco, com ou sem aspas depois dele. Em `"W/abc"`, com as aspas por fora, ele faz
    parte do texto de um etag forte, que sai como `W/abc`. O resultado não deve passar por aqui de novo.
    """
    cabecalho = (cabecalho or "").strip()
    fraco = cabecalho[:2].upper() == "W/"
    etiqueta = (cabecalho[2:] if fraco else cabecalho).strip('"')
    if not etiqueta:
        return None
    return f'W/"{etiqueta}"' if fraco else etiqueta


def etag_fraco(etag: str | None) -> bool:
    """Se o etag, já normalizado, é fraco. As aspas o separam do forte cujo texto começa com W/."""
    return etag is not None and etag.startswith('W/"') and etag.endswith('"')


def _etiqueta(etag: str) -> str:
    """O texto do etag já normalizado, sem a marca de fraco."""
    return etag[3:-1] if etag_fraco(etag) else etag


def conferir_cabecalhos(resposta, entrada: dict, inicio: int = 0) -> None:
    """Confere status e cabeçalhos com a listagem. `inicio` é o byte a partir do qual o arquivo foi pedido.

    O arquivo inteiro vem com 200 e, quando estão na resposta, Content-Length e etag iguais aos da
    listagem; aí não importa se o etag é forte ou fraco, porque nada é emendado. A continuação vem com 206, e
    nela o etag forte e o Content-Range são obrigatórios: sem eles, os bytes novos podem não ser a sequência
    dos que já chegaram. O 200 também serve de resposta a um pedido de continuação, e quem lê recomeça do zero.
    """
    nome, total = entrada["nome"], entrada["bytes"]
    if resposta.status == 0:
        raise DownloadIncompleto(f"{nome}: a conexão com a Receita falhou")
    if resposta.status >= 500:
        raise DownloadIncompleto(f"{nome}: a Receita respondeu {resposta.status}")
    continuacao = inicio > 0 and resposta.status == 206
    if resposta.status != 200 and not continuacao:
        raise DownloadInvalido(f"{nome}: a Receita respondeu {resposta.status}")
    esperado = total - inicio if continuacao else total
    declarado = resposta.cabecalho("content-length")
    if declarado is not None and declarado.strip() != str(esperado):
        raise DownloadInvalido(f"{nome}: Content-Length {declarado.strip()[:20]} difere dos {esperado} bytes "
                               + ("que faltam" if continuacao else "da listagem"))
    etag = normalizar_etag(resposta.cabecalho("etag"))
    if etag is not None and _etiqueta(etag) != _etiqueta(entrada["etag"]):
        raise DownloadInvalido(f"{nome}: o etag da resposta difere do da listagem; o arquivo mudou depois da listagem")
    if continuacao:
        if etag is None:
            raise DownloadInvalido(f"{nome}: a continuação veio sem etag; não dá para saber se é da mesma versão")
        if etag_fraco(etag) or etag_fraco(entrada["etag"]):
            raise DownloadInvalido(f"{nome}: a continuação tem etag fraco, que não garante os mesmos bytes")
        trecho = (resposta.cabecalho("content-range") or "").strip()
        if trecho.lower() != f"bytes {inicio}-{total - 1}/{total}":
            raise DownloadInvalido(f"{nome}: Content-Range {trecho[:60]!r} não é o trecho pedido, do byte {inicio} ao fim de {total}")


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


def _descompactar(blocos) -> int:
    """Bytes descompactados do único arquivo do zip; deflate, tamanho e CRC conferidos no caminho."""
    return sum(len(parte) for parte in membro_unico(blocos))


# ---------- leitura que atravessa as quedas ----------

class _Recomecar(Exception):
    """O que já foi lido não tem continuação: quem lê volta ao byte 0, com novos `blocos`."""


class _Leitura:
    """Os bytes de um zip da listagem, em ordem, com a conexão reaberta no ponto em que ela caiu.

    Só há continuação para bytes que vieram com o etag da listagem, e forte. Resposta sem etag, ou com etag fraco, que cai no meio
    volta ao começo, porque não dá para saber de que versão são os bytes já lidos. Também volta quando o servidor ignora o Range e
    manda o arquivo inteiro: a resposta que chegou fica aberta, e os `blocos` seguintes saem dela.
    """

    def __init__(self, coletor: Coletor, url: str, entrada: dict, relogio) -> None:
        self._coletor, self._url, self._entrada, self._relogio = coletor, url, entrada, relogio
        self._conexao = contextlib.ExitStack()
        self._resposta: RespostaEmFluxo | None = None
        self._sem_avanco = self._segmentos = 0
        self._mais_longe = 0  # o maior ponto confirmado a que a leitura já chegou, mesmo que ele tenha se perdido
        self.tentativas = 0
        self.confirmada = False  # os bytes lidos até aqui vieram com o etag da listagem, e ele é forte
        self.lido_em: str | None = None
        self.desde: float | None = None  # começo da resposta que trouxe o primeiro byte aproveitado nesta execução

    def __enter__(self) -> _Leitura:
        return self

    def __exit__(self, *_) -> None:
        self._fechar()

    def _fechar(self) -> None:
        self._resposta = None
        self._conexao.close()

    def _abrir(self, inicio: int) -> None:
        """Pede o arquivo a partir de `inicio`. Se vier inteiro no lugar da continuação, a resposta fica aberta e sai _Recomecar."""
        self.tentativas += 1
        agora = self._relogio()
        resposta = self._conexao.enter_context(self._coletor.fluxo(self._url, inicio))
        conferir_cabecalhos(resposta, self._entrada, inicio)
        do_comeco = resposta.status == 200
        if do_comeco or self.desde is None:
            self.desde = agora
        etag = normalizar_etag(resposta.cabecalho("etag"))
        self.confirmada = etag is not None and not etag_fraco(etag) and not etag_fraco(self._entrada["etag"])
        self.lido_em = resposta.coletado_em
        self._resposta = resposta
        if do_comeco and inicio:
            raise _Recomecar

    def blocos(self, posicao: int = 0) -> Iterator[bytes]:
        """Os blocos a partir de `posicao` até o último byte da listagem. Quem já tem os anteriores garante que são da mesma versão.

        Termina só com o arquivo inteiro; antes disso, sai com erro ou com _Recomecar.
        """
        nome, total = self._entrada["nome"], self._entrada["bytes"]
        if posicao:
            self.confirmada, self._mais_longe = True, max(self._mais_longe, posicao)
        while posicao < total:
            antes, queda = posicao, None
            try:
                if self._resposta is None:
                    self._abrir(posicao)
                for bloco in self._resposta.blocos:
                    posicao += len(bloco)
                    if posicao > total:
                        raise DownloadInvalido(f"{nome}: a resposta passa dos {total} bytes da listagem")
                    yield bloco
            except (FalhaDeRede, DownloadIncompleto) as erro:
                queda = erro
            self._fechar()
            if posicao < total:
                # A continuação avança com qualquer byte novo. A leitura do zero, só se passar do ponto mais longe de antes: reler o
                # que já tinha vindo não é avanço, senão o servidor que sempre ignora o Range zeraria a conta a cada queda. O que
                # veio sem etag forte se perde.
                avancou = self.confirmada and posicao > (antes or self._mais_longe)
                if self.confirmada:
                    self._mais_longe = max(self._mais_longe, posicao)
                self._esperar(queda or DownloadIncompleto(f"{nome}: a conexão terminou em {posicao} de {total} bytes"), avancou, posicao)
                if posicao and not self.confirmada:
                    raise _Recomecar

    def _esperar(self, queda: ErroDeColeta, avancou: bool, posicao: int) -> None:
        """A pausa antes da tentativa seguinte, ou o erro quando não há mais tentativa."""
        if avancou:
            self._sem_avanco = 0
            self._segmentos += 1
            if self._segmentos == MAX_SEGMENTOS:
                raise DownloadIncompleto(f"{self._entrada['nome']}: a conexão caiu {MAX_SEGMENTOS} vezes e só chegaram {posicao} de "
                                         f"{self._entrada['bytes']} bytes")
            self._coletor.dormir(PAUSA_CONTINUACAO)
            return
        self._sem_avanco += 1
        if self._sem_avanco == MAX_TENTATIVAS:
            raise queda
        self._coletor.dormir(PAUSAS[self._sem_avanco - 1])


# ---------- arquivo parcial ----------

def _marca(parcial: Path) -> Path:
    """O arquivo ao lado do `.parcial` que diz de que versão ele é."""
    return parcial.with_name(parcial.name + ".etag")


def _versao(entrada: dict) -> dict:
    return {"etag": entrada["etag"], "bytes": entrada["bytes"]}


def _apagar_parcial(parcial: Path) -> None:
    _marca(parcial).unlink(missing_ok=True)  # antes do parcial: sem a marca, ele não é aproveitado
    parcial.unlink(missing_ok=True)


def _aproveitar_parcial(parcial: Path, entrada: dict) -> int:
    """Quantos bytes do `.parcial` valem para continuar. O que não é desta versão da listagem é apagado."""
    try:
        marca, tamanho = json.loads(_marca(parcial).read_text(encoding="utf-8")), parcial.stat().st_size
    except (OSError, ValueError):
        marca, tamanho = None, 0
    if marca == _versao(entrada) and not etag_fraco(entrada["etag"]) and 0 < tamanho < entrada["bytes"]:
        return tamanho
    _apagar_parcial(parcial)
    return 0


def _completar_parcial(leitura: _Leitura, entrada: dict, parcial: Path) -> None:
    """Leva o `.parcial` até o tamanho da listagem, continuando o que já estava em disco."""
    posicao = _aproveitar_parcial(parcial, entrada)
    while True:
        marcado = posicao > 0
        try:
            with parcial.open("ab" if posicao else "wb") as saida:
                for bloco in leitura.blocos(posicao):
                    if leitura.confirmada and not marcado:
                        _marca(parcial).write_text(json.dumps(_versao(entrada)) + "\n", encoding="utf-8", newline="\n")
                        marcado = True
                    saida.write(bloco)
            return
        except _Recomecar:
            _apagar_parcial(parcial)
            posicao = 0


def _conferir_inteiro(parcial: Path, entrada: dict) -> tuple[str, int]:
    """SHA-256 e bytes descompactados do arquivo em disco, com deflate, tamanho, CRC e diretório central conferidos."""
    soma = hashlib.sha256()
    with parcial.open("rb") as arquivo:
        def blocos():
            while bloco := arquivo.read(TAMANHO_DO_BLOCO):
                soma.update(bloco)
                yield bloco

        fonte = blocos()
        try:
            descompactados = _descompactar(fonte)
        except ArquivoInvalido as erro:
            raise DownloadInvalido(f"{entrada['nome']}: {erro}") from None
        for _ in fonte:  # o resto do zip, o diretório central, também entra na soma
            pass
    _conferir_diretorio_central(parcial, entrada["nome"], descompactados)
    return soma.hexdigest(), descompactados


# ---------- as duas entradas ----------

def baixar_arquivo(coletor: Coletor, url: str, entrada: dict, pasta: Path, relogio=time.perf_counter) -> dict:
    """Baixa um zip da listagem para `pasta`, passando por `<nome>.parcial`, e devolve o registro do manifesto.

    `entrada` é uma linha da listagem da pasta (nome, bytes, etag, modificado_em). Queda de conexão e
    resposta mais curta que a listagem continuam do byte em que pararam, até MAX_SEGMENTOS vezes. Tentativa
    que não avança, como a de um erro 5xx, tem até MAX_TENTATIVAS seguidas, com as PAUSAS entre elas. Todas contam no
    teto. Qualquer outra divergência para na hora e apaga o que veio. O nome final só aparece depois das conferências.

    Quando as tentativas ou o teto acabam, o `.parcial` fica para a execução seguinte. No registro,
    `tentativas` conta todos os pedidos do arquivo, e `segundos` vai do primeiro pedaço aproveitado
    nesta execução ao fim da conferência.
    """
    nome = entrada["nome"]
    destino = destino_seguro(pasta, nome)
    if not entrada.get("bytes") or not entrada.get("etag"):
        raise DownloadInvalido(f"{nome}: a listagem não traz tamanho e etag")
    pasta.mkdir(parents=True, exist_ok=True)
    parcial = pasta / f"{nome}.parcial"
    try:
        with _Leitura(coletor, url, entrada, relogio) as leitura:
            _completar_parcial(leitura, entrada, parcial)
        sha256, descompactados = _conferir_inteiro(parcial, entrada)
        os.replace(parcial, destino)
    except BaseException as erro:
        if isinstance(erro, DownloadInvalido) and not isinstance(erro, DownloadIncompleto):
            _apagar_parcial(parcial)
        else:
            _aproveitar_parcial(parcial, entrada)  # só fica em disco o que a próxima execução pode continuar
        raise
    _marca(parcial).unlink(missing_ok=True)
    return {"nome": nome, "bytes": entrada["bytes"], "etag": entrada["etag"], "modificado_em": entrada.get("modificado_em"),
            "sha256": sha256, "bytes_descompactados": descompactados, "baixado_em": leitura.lido_em,
            "segundos": round(relogio() - leitura.desde, 1), "tentativas": leitura.tentativas}


def ler_sem_gravar(coletor: Coletor, url: str, entrada: dict, leitor, relogio=time.perf_counter):
    """Lê um zip da listagem direto da resposta, sem gravar em disco nem no cache.

    `leitor` recebe os blocos do zip e devolve o resultado da leitura (por exemplo,
    `contar_socios`). Valem as conferências do download: status, Content-Length, etag, tamanho da
    listagem e CRC. Valem também a continuação e os limites dele: depois de uma queda, o mesmo leitor
    segue do byte em que parou, e só recomeça do zero, com o leitor chamado de novo, se a resposta não
    puder ser continuada. Devolve (resultado, registro com nome, bytes, segundos e tentativas).
    """
    nome = entrada["nome"]
    if not entrada.get("bytes") or not entrada.get("etag"):
        raise DownloadInvalido(f"{nome}: a listagem não traz tamanho e etag")
    with _Leitura(coletor, url, entrada, relogio) as leitura:
        while True:
            fonte = leitura.blocos()
            try:
                resultado = leitor(fonte)
                for _ in fonte:  # o resto do zip: o diretório central
                    pass
                break
            except _Recomecar:
                continue
            except ArquivoInvalido as erro:
                # Resposta cortada não chega aqui: `blocos` só termina com o arquivo inteiro.
                raise DownloadInvalido(f"{nome}: {erro}") from None
    return resultado, {"nome": nome, "bytes": entrada["bytes"], "etag": entrada["etag"], "lido_em": leitura.lido_em,
                       "segundos": round(relogio() - leitura.desde, 1), "tentativas": leitura.tentativas}
