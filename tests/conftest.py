"""Nenhum ensaio usa o histórico de retiradas da máquina."""
from itertools import count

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
