"""Zips com método de compressão fora do contrato dos leitores, que só aceitam STORED e DEFLATED."""
import io
import traceback
import zipfile

import pytest

# Método e se o conteúdo compactado vem estragado. O LZMA estragado levanta lzma.LZMAError, que nenhum leitor trata como erro de zip.
FORA_DO_CONTRATO = [pytest.param(zipfile.ZIP_LZMA, False, id="lzma"), pytest.param(zipfile.ZIP_LZMA, True, id="lzma-estragado"),
                    pytest.param(zipfile.ZIP_BZIP2, False, id="bzip2"), pytest.param(zipfile.ZIP_BZIP2, True, id="bzip2-estragado")]
_ANTES_DO_FLUXO = {zipfile.ZIP_LZMA: 9, zipfile.ZIP_BZIP2: 0}  # no LZMA, a versão e as propriedades vêm antes


def recomprimir(corpo: bytes, metodo: int, estragado: bool = False, so: str | None = None) -> bytes:
    """O mesmo zip com os membros, ou só o `so`, em outro método. Estragado, o começo do fluxo compactado deles não se lê."""
    saida, trocados = io.BytesIO(), []
    with zipfile.ZipFile(io.BytesIO(corpo)) as antes, zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as depois:
        for membro in antes.infolist():
            trocar = so is None or membro.filename == so
            depois.writestr(membro.filename, antes.read(membro), metodo if trocar else None)
            if trocar:
                trocados.append(depois.getinfo(membro.filename))
    assert trocados, "nenhum membro trocou de método"
    novo = bytearray(saida.getvalue())
    for membro in trocados if estragado else ():
        nome_e_extra = sum(int.from_bytes(novo[membro.header_offset + posicao:membro.header_offset + posicao + 2], "little") for posicao in (26, 28))
        inicio = membro.header_offset + 30 + nome_e_extra + _ANTES_DO_FLUXO[metodo]
        novo[inicio:inicio + 8] = b"\xff" * 8
    return bytes(novo)


def proibir_abertura(monkeypatch) -> None:
    """A recusa tem de vir do diretório central, antes de abrir qualquer membro. Chamar depois de montar o zip: gravar também abre."""
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda *_, **__: pytest.fail("abriu um membro do zip"))


def conferir_recusa(monkeypatch, ler, excecao: type[Exception], mensagem: str, segredos=()) -> None:
    """`ler` recusa com a exceção do módulo, sem conteúdo do arquivo nela nem no erro de origem, e sem ter aberto nenhum membro."""
    for proibir in (False, True):  # a primeira volta mostra o que escapa da leitura de verdade
        if proibir:
            proibir_abertura(monkeypatch)
        with pytest.raises(excecao, match=mensagem) as erro:
            ler()
        texto = "".join(traceback.format_exception(erro.value, limit=0))
        assert erro.value.__cause__ is None and not any(segredo in texto for segredo in segredos)
