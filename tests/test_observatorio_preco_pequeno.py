"""O preço positivo que seis casas zerariam é o mesmo nas páginas de material, de órgão e de fornecedor. Registros fictícios, sem rede."""
import json
import re
import socket
from dataclasses import replace

import pytest

from observatorio import exportar, gerar, precos
from tests.ficticio import DISTRIBUIDORA, ficha, registro
from tests.test_observatorio_acervo import A, cadastro, carga
from tests.test_observatorio_ipca import serie

ORGAOS = [str(300001 + i) for i in range(6)]
ZERO = re.compile(r"R\$ 0,00(?!\d)")
MES_DE_REFERENCIA, JUNHO = "2026-11-10", "2026-06-15"  # em junho de 2026 o índice fictício é 490; em novembro, 495


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def gerado(pasta, preco: float, com_ipca: bool, data: str = MES_DE_REFERENCIA) -> tuple[dict, dict[str, str]]:
    """Seis órgãos com 20 compras cada, todas da distribuidora e pelo mesmo preço. Devolve os preços do JSON e das duas fichas e as três páginas."""
    registros = [registro(1 + 20 * i + j, codigoUasg=uasg, nomeUasg=f"UNIDADE {uasg}", precoUnitario=preco, dataCompra=data)
                 for i, uasg in enumerate(ORGAOS) for j in range(20)]
    com = serie() if com_ipca else None
    gerar.gerar(carga(registros, A), cadastro(), pasta, serie=com)
    tratados = replace(gerar.tratar(carga(registros, A), cadastro()), ipca=com)
    do_material = json.loads((pasta / "dados" / "pdm" / "500.json").read_text(encoding="utf-8"))
    do_orgao, do_fornecedor = ficha(tratados, "orgao", ORGAOS[0]), ficha(tratados, "fornecedor", DISTRIBUIDORA)
    grupo, (comparacao,), (item,) = do_material["codigos"][0]["unidades"][0], do_orgao["comparacoes"], do_fornecedor["itens"]
    pares, lados = comparacao["pares"], (item["do_fornecedor"], item["de_todos"])
    na_comparacao = [comparacao["mediana"], pares["q1"], pares["mediana"], pares["q3"]]  # corrigidos, se há a série
    valores = {"época": [grupo["resumo"]["mediana"], *(lado["mediana"] for lado in lados)]}
    if com_ipca:
        valores["época"].append(comparacao["mediana_da_epoca"])
        valores["corrigido"] = [grupo["corrigido"]["resumo"]["mediana"], *(lado["mediana_corrigida"] for lado in lados), *na_comparacao]
    else:
        valores["época"] += na_comparacao
    assert comparacao["razao"] == 1.0
    paginas = {nome: (pasta / nome).read_text(encoding="utf-8").replace("\N{NO-BREAK SPACE}", " ")
               for nome in ("material/500.html", f"orgao/{ORGAOS[0]}.html", f"fornecedor/{DISTRIBUIDORA}.html")}
    return valores, paginas


@pytest.mark.parametrize("com_ipca", [False, True])
@pytest.mark.parametrize("preco,texto", [(4e-7, "R$ 4,00 × 10⁻⁷"), (1e-7, "R$ 1,00 × 10⁻⁷"), (5e-7, "R$ 5,00 × 10⁻⁷")])
def test_preco_que_seis_casas_zerariam_e_o_mesmo_nas_tres_paginas(tmp_path, preco, texto, com_ipca):
    assert round(preco, 6) == 0.0
    valores, paginas = gerado(tmp_path / "site", preco, com_ipca)
    assert {quando: set(lidos) for quando, lidos in valores.items()} == {quando: {preco} for quando in valores}
    assert [nome for nome, pagina in paginas.items() if texto not in pagina or ZERO.search(pagina)] == []


def test_preco_pequeno_corrigido_pelo_ipca_e_o_mesmo_nas_tres_paginas(tmp_path):
    valores, paginas = gerado(tmp_path / "site", 4e-7, True, JUNHO)
    assert {quando: set(lidos) for quando, lidos in valores.items()} == {"época": {4e-7}, "corrigido": {4.040816e-7}}
    for pagina in paginas.values():
        assert "R$ 4,00 × 10⁻⁷" in pagina and "R$ 4,04 × 10⁻⁷" in pagina and not ZERO.search(pagina)


@pytest.mark.parametrize("com_ipca", [False, True])
@pytest.mark.parametrize("preco,gravado,texto", [
    (0.000001, "1e-06", "R$ 0,000001"), (10.0, "10.0", "R$ 10,00"), (12.3456789, "12.345679", "R$ 12,35")])
def test_preco_normal_continua_com_seis_casas(tmp_path, preco, gravado, texto, com_ipca):
    valores, paginas = gerado(tmp_path / "site", preco, com_ipca)
    assert {json.dumps(valor) for lidos in valores.values() for valor in lidos} == {gravado}
    assert [nome for nome, pagina in paginas.items() if texto not in pagina] == []


@pytest.mark.parametrize("arredondar", [precos.arredondar_preco, exportar._preco])
def test_arredondamento_so_muda_o_que_seis_casas_zerariam(arredondar):
    for valor in (0.0, 5.1e-7, 0.000001, 0.0000014, 1 / 3, 10.0, 12.3456789, 1e15):
        assert repr(arredondar(valor)) == repr(round(valor, 6))
    assert [arredondar(valor) for valor in (4e-7, 5e-7, 1.23456789e-100, 5e-324)] == [4e-7, 5e-7, 1.234568e-100, 5e-324]
