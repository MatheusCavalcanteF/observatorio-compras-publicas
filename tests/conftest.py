"""Nenhum ensaio usa o histórico de retiradas da máquina. Os links para testar destinos de saída também são criados aqui."""
import os
import shutil
from itertools import count
from pathlib import Path

import pytest

from observatorio import retiradas


@pytest.fixture(scope="session", autouse=True)
def historico_da_sessao(tmp_path_factory):
    with pytest.MonkeyPatch.context() as troca:
        troca.setattr(retiradas, "HISTORICO", tmp_path_factory.mktemp("sessao") / "historico.json")
        yield count()


@pytest.fixture(autouse=True)
def historico_privado(historico_da_sessao, monkeypatch):
    caminho = retiradas.HISTORICO.with_name(f"privado-{next(historico_da_sessao)}.json")
    monkeypatch.setattr(retiradas, "HISTORICO", caminho)
    return caminho


@pytest.fixture
def fazer_link(monkeypatch):
    """Cria um link simbólico. Sem privilégio para isso, como é comum no Windows, uma cópia do alvo passa a responder como link."""
    def fazer(link: Path, alvo: Path) -> None:
        try:
            os.symlink(alvo, link, target_is_directory=not alvo.is_file())
        except OSError:
            if alvo.is_dir():
                shutil.copytree(alvo, link)
            elif alvo.exists():
                shutil.copyfile(alvo, link)
            original = Path.is_symlink
            monkeypatch.setattr(Path, "is_symlink", lambda caminho: caminho == link or original(caminho))
    return fazer


@pytest.fixture
def fazer_juncao():
    """Cria uma junção de pasta, que só existe no Windows e não exige privilégio."""
    if os.name != "nt":
        pytest.skip("junção de pasta só existe no Windows")
    import _winapi
    return lambda link, alvo: _winapi.CreateJunction(str(alvo), str(link))
