"""Coleta retomável, anexos de versão e fluxo de testes. A fonte é falsa e qualquer conexão é recusada."""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pyarrow.parquet as pq
import pytest

from investigacao import coleta, comum
from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from investigacao.m05_precos import CriterioDesconhecido
from observatorio import coletar, exportar, fornecedores, gerar, precos, publicar, site
from tests import ficticio
from tests.ficticio import registro

RAIZ = Path(__file__).resolve().parent.parent
SEGREDOS = (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, "INDUSTRIA", "DISTRIBUIDORA", ficticio.DISTRIBUIDORA,
            ficticio.INDUSTRIA)


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


@pytest.fixture(autouse=True)
def paginas_curtas(monkeypatch):
    """Com 20 registros por página, os 58 do material 500 dão três páginas."""
    monkeypatch.setattr(coletar, "TAMANHO_DA_PAGINA", 20)


MATERIAIS = [{"codigoPdm": 500, "codigoClasse": 7510, "statusPdm": True}, {"codigoPdm": 600, "codigoClasse": 8110, "statusPdm": True},
             {"codigoPdm": 601, "codigoClasse": 8110, "statusPdm": True}, {"codigoPdm": 602, "codigoClasse": 8110, "statusPdm": False}]


class Fonte:
    """A API em memória: catálogo de PDM e pesquisa de preços, com páginas, falhas marcadas e pedidos anotados."""

    def __init__(self, registros=None, materiais=MATERIAIS):
        self.registros = ficticio.registros() if registros is None else registros
        self.materiais = materiais
        self.pedidos: list[tuple[str, int]] = []
        self.falhas: dict[tuple[str, int], list] = {}  # (consulta, página): status ou exceções, na ordem
        self.antes_de_responder = lambda consulta, pagina: None
        self.mudar_corpo = lambda consulta, pagina, corpo: corpo

    def __call__(self, url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        partes = urlsplit(url)
        pedido = dict(parse_qsl(partes.query))
        pagina, tamanho = int(pedido["pagina"]), int(pedido["tamanhoPagina"])
        base = f"https://{partes.hostname}{partes.path}"
        if base == comum.PDM:
            consulta = f"classe-{pedido['codigoClasse']}"
            achados = [material for material in self.materiais if str(material["codigoClasse"]) == pedido["codigoClasse"]]
        else:
            assert base == comum.PRECO_MATERIAL
            consulta = {"codigoPdm": "pdm", "codigoItemCatalogo": "codigo"}[pedido["tipo"]] + f"-{pedido['codigo']}"
        self.pedidos.append((consulta, pagina))
        if self.falhas.get((consulta, pagina)):
            falha = self.falhas[(consulta, pagina)].pop(0)
            if isinstance(falha, BaseException):
                raise falha
            return falha, {}, b""
        self.antes_de_responder(consulta, pagina)
        if base != comum.PDM:
            achados = [r for r in self.registros if str(r[pedido["tipo"]]) == pedido["codigo"]]
        paginas = -(-len(achados) // tamanho)
        envelope = {"resultado": achados[(pagina - 1) * tamanho:pagina * tamanho], "totalRegistros": len(achados),
                    "totalPaginas": paginas, "paginasRestantes": max(0, paginas - pagina)}
        envelope = self.mudar_corpo(consulta, pagina, envelope)
        return 200, {"Content-Type": "application/json"}, envelope if isinstance(envelope, bytes) else json.dumps(envelope).encode()


def rodar(pasta: Path, fonte: Fonte, teto=None, avisar=lambda linha: None, **pedido) -> dict:
    """Uma execução da coleta, como a linha de comando faz: cliente novo sobre a mesma pasta."""
    cliente = coletar.novo_coletor(pasta, teto=teto, transporte=fonte, dormir=lambda segundos: None)
    return coletar.coletar(pasta, coletor=cliente, avisar=avisar, **pedido)


def ponto(pasta: Path, consulta: str) -> dict:
    return json.loads((pasta / "consultas" / f"{consulta}.json").read_text(encoding="utf-8"))


def gravados(pasta: Path, consulta: str) -> list[dict]:
    return [json.loads(linha) for linha in (pasta / "consultas" / f"{consulta}.jsonl").read_bytes().split(b"\n") if linha]


def do_material(pdm: int) -> list[dict]:
    return [r for r in ficticio.registros() if r["codigoPdm"] == pdm]


# ---------- paginação e checkpoint ----------

def test_pagina_ate_a_ultima_e_guarda_o_checkpoint(tmp_path):
    fonte = Fonte()
    resumo = rodar(tmp_path / "c", fonte, pdms=[500])
    assert fonte.pedidos == [("pdm-500", 1), ("pdm-500", 2), ("pdm-500", 3)]
    assert gravados(tmp_path / "c", "pdm-500") == do_material(500)
    feito = ponto(tmp_path / "c", "pdm-500")
    assert (feito["total"], feito["concluida"], [pagina["registros"] for pagina in feito["paginas"]]) == (58, True, [20, 20, 18])
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", pagina["coletada_em"]) for pagina in feito["paginas"])
    assert (resumo["concluida"], resumo["consultas"], resumo["consultas_concluidas"], resumo["registros"]) == (True, 1, 1, 58)


def test_pede_paginas_de_500_registros():
    # A fixture encurta a página nos testes; o valor de produção está no código.
    assert re.search(r"^TAMANHO_DA_PAGINA = 500$", Path(coletar.__file__).read_text(encoding="utf-8"), re.MULTILINE)


def test_classe_vira_os_materiais_ativos_dela(tmp_path):
    fonte = Fonte()
    resumo = rodar(tmp_path / "c", fonte, classes=[8110])
    assert fonte.pedidos == [("classe-8110", 1), ("pdm-600", 1), ("pdm-601", 1)]
    assert resumo["classes"] == {"8110": {"pdms": 2, "inativos_fora": 1}}
    assert ponto(tmp_path / "c", "pdm-601")["total"] == 0 and ponto(tmp_path / "c", "pdm-601")["concluida"] is True


def test_classe_pdm_e_codigo_na_mesma_rodada_sem_consulta_repetida(tmp_path):
    fonte = Fonte()
    resumo = rodar(tmp_path / "c", fonte, classes=[8110], pdms=[600], codigos=[100, 100])
    assert Counter(consulta for consulta, _ in fonte.pedidos) == {"classe-8110": 1, "pdm-600": 1, "pdm-601": 1, "codigo-100": 3}
    assert resumo["consultas"] == 3 and len(gravados(tmp_path / "c", "codigo-100")) == 58


def test_catalogo_que_ignora_o_filtro_de_classe_interrompe(tmp_path):
    fonte = Fonte()
    fonte.mudar_corpo = lambda consulta, pagina, corpo: {**corpo, "resultado": MATERIAIS[:3]} if "classe" in consulta else corpo
    with pytest.raises(precos.ContratoInvalido, match="classe 8110"):
        rodar(tmp_path / "c", fonte, classes=[8110])
    assert fonte.pedidos == [("classe-8110", 1)]


@pytest.mark.parametrize("ativo", [True, False])
def test_catalogo_com_pdm_zero_e_recusado_antes_de_gravar_a_classe(tmp_path, ativo):
    """Zero não é código de PDM. Gravado no estado, a pasta inteira deixaria de abrir."""
    fonte = Fonte(materiais=[*MATERIAIS, {"codigoPdm": 0, "codigoClasse": 8110, "statusPdm": ativo}])
    with pytest.raises(precos.ContratoInvalido, match="classe 8110, página 1"):
        rodar(tmp_path / "c", fonte, classes=[8110])
    assert ler(tmp_path / "c" / "estado.json")["classes"] == {}
    fonte.materiais = MATERIAIS
    assert rodar(tmp_path / "c", fonte)["concluida"] is True  # a pasta continua boa, e a retomada lê a classe de novo


@pytest.mark.parametrize("pedido", [{}, {"pdms": [0]}, {"pdms": [-5]}, {"codigos": ["100"]}, {"classes": [True]}, {"pdms": [1.5]}])
def test_pedido_vazio_ou_com_codigo_invalido_e_recusado(tmp_path, pedido):
    fonte = Fonte()
    with pytest.raises(ValueError):
        rodar(tmp_path / "c", fonte, **pedido)
    assert not fonte.pedidos


# ---------- retomada ----------

def rodada_inteira(pasta: Path) -> list[dict]:
    rodar(pasta, Fonte(), pdms=[500, 600])
    return gravados(pasta, "pdm-500") + gravados(pasta, "pdm-600")


def test_erro_da_fonte_interrompe_e_a_retomada_comeca_na_pagina_seguinte(tmp_path):
    fonte = Fonte()
    fonte.falhas[("pdm-500", 2)] = [500, 0, 503]  # as três tentativas do cliente
    with pytest.raises(coletar.RespostaInesperada, match="503"):
        rodar(tmp_path / "c", fonte, pdms=[500, 600])
    assert fonte.pedidos == [("pdm-500", 1)] + [("pdm-500", 2)] * 3
    fonte.pedidos.clear()
    resumo = rodar(tmp_path / "c", fonte)  # sem repetir o pedido: ele está na pasta
    assert fonte.pedidos == [("pdm-500", 2), ("pdm-500", 3), ("pdm-600", 1)]
    assert resumo["concluida"] is True
    assert gravados(tmp_path / "c", "pdm-500") + gravados(tmp_path / "c", "pdm-600") == rodada_inteira(tmp_path / "d")


def test_teto_interrompe_e_cada_execucao_tem_o_seu(tmp_path):
    fonte = Fonte()
    for esperado in ([("pdm-500", 1), ("pdm-500", 2)], [("pdm-500", 3), ("pdm-600", 1)]):
        fonte.pedidos.clear()
        if esperado[0][1] == 1:
            with pytest.raises(coleta.TetoAtingido):
                rodar(tmp_path / "c", fonte, teto=2, pdms=[500, 600])
        else:
            assert rodar(tmp_path / "c", fonte, teto=2, pdms=[500, 600])["concluida"] is True
        assert fonte.pedidos == esperado


def test_interrupcao_pelo_teclado_nao_perde_pagina(tmp_path):
    fonte = Fonte()
    fonte.falhas[("pdm-500", 3)] = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        rodar(tmp_path / "c", fonte, pdms=[500])
    assert len(ponto(tmp_path / "c", "pdm-500")["paginas"]) == 2
    fonte.pedidos.clear()
    rodar(tmp_path / "c", fonte)
    assert fonte.pedidos == [("pdm-500", 3)] and gravados(tmp_path / "c", "pdm-500") == do_material(500)


@pytest.mark.parametrize("vezes", [1, 5000])  # sobra menor e maior do que o resto da consulta
def test_queda_no_meio_da_gravacao_e_desfeita_na_retomada(tmp_path, vezes):
    fonte = Fonte()
    with pytest.raises(coleta.TetoAtingido):
        rodar(tmp_path / "c", fonte, teto=1, pdms=[500])
    with (tmp_path / "c" / "consultas" / "pdm-500.jsonl").open("ab") as arquivo:
        arquivo.write(b'{"idItemCompra": 21, "metade de uma pag' * vezes)  # gravou parte da página e caiu antes do checkpoint
    rodar(tmp_path / "c", fonte)
    assert gravados(tmp_path / "c", "pdm-500") == do_material(500)
    assert coletar.carregar_carga(tmp_path / "c").lotes == [do_material(500)]


def test_rodada_concluida_nao_faz_pedido_e_material_novo_so_acrescenta(tmp_path):
    fonte = Fonte()
    rodar(tmp_path / "c", fonte, pdms=[600])
    fonte.pedidos.clear()
    assert rodar(tmp_path / "c", fonte, pdms=[600])["concluida"] is True and fonte.pedidos == []
    resumo = rodar(tmp_path / "c", fonte, pdms=[500])
    assert {consulta for consulta, _ in fonte.pedidos} == {"pdm-500"} and resumo["consultas"] == 2


def test_classe_ja_descoberta_nao_e_pedida_de_novo(tmp_path):
    fonte = Fonte()
    with pytest.raises(coleta.TetoAtingido):
        rodar(tmp_path / "c", fonte, teto=2, classes=[8110])
    fonte.pedidos.clear()
    rodar(tmp_path / "c", fonte)
    assert fonte.pedidos == [("pdm-601", 1)]


def test_consulta_adulterada_nao_e_retomada(tmp_path):
    fonte = Fonte()
    with pytest.raises(coleta.TetoAtingido):
        rodar(tmp_path / "c", fonte, teto=2, pdms=[500])
    arquivo = tmp_path / "c" / "consultas" / "pdm-500.jsonl"
    arquivo.write_bytes(arquivo.read_bytes().replace(b'"quantidade":100.0', b'"quantidade":900.0', 1))
    with pytest.raises(coletar.ColetaCorrompida, match="pdm-500"):
        rodar(tmp_path / "c", fonte)


@pytest.mark.parametrize("onde", ["escrita", "troca"])
def test_falha_na_gravacao_preserva_o_arquivo_e_nao_deixa_sobra(tmp_path, monkeypatch, onde):
    destino = tmp_path / "estado.json"
    coletar._gravar_inteiro(destino, {"versao": 1})
    antes = destino.read_bytes()

    def falhar(*_):
        raise PermissionError("arquivo em uso")

    def cortar(caminho, conteudo):
        caminho.write_bytes(b'{"versao":')
        raise OSError("disco cheio, arquivo em uso")
    monkeypatch.setattr(*((Path, "replace", falhar) if onde == "troca" else (exportar, "gravar_json", cortar)))
    with pytest.raises(OSError, match="em uso"):
        coletar._gravar_inteiro(destino, {"versao": 2})
    assert [item.name for item in tmp_path.iterdir()] == ["estado.json"] and destino.read_bytes() == antes


def test_bloqueio_da_fonte_para_e_so_volta_com_ordem_explicita(tmp_path):
    fonte = Fonte()
    fonte.falhas[("pdm-500", 1)] = [429, 429, 429]
    with pytest.raises(coleta.FonteBloqueada):
        rodar(tmp_path / "c", fonte, pdms=[500])
    fonte.pedidos.clear()
    with pytest.raises(coleta.FonteBloqueada, match="depois-de-bloqueio"):
        coletar.novo_coletor(tmp_path / "c", transporte=fonte)
    assert fonte.pedidos == []
    cliente = coletar.novo_coletor(tmp_path / "c", transporte=fonte, dormir=lambda segundos: None, depois_de_bloqueio=True)
    assert coletar.coletar(tmp_path / "c", coletor=cliente)["concluida"] is True


# ---------- a fonte muda durante a coleta ----------

def test_total_que_muda_entre_paginas_recomeca_a_consulta(tmp_path):
    fonte = Fonte()
    novo = registro(59)

    def entrar_registro(consulta, pagina):
        if pagina == 2 and novo not in fonte.registros:
            fonte.registros.insert(0, novo)  # tudo anda uma posição: a página 2 repetiria um registro da 1
    fonte.antes_de_responder = entrar_registro
    rodar(tmp_path / "c", fonte, pdms=[500])
    assert fonte.pedidos == [("pdm-500", pagina) for pagina in (1, 2, 1, 2, 3)]
    assert gravados(tmp_path / "c", "pdm-500") == [novo, *do_material(500)]


def test_registro_novo_no_fim_tambem_recomeca_a_consulta(tmp_path):
    fonte = Fonte()
    fonte.antes_de_responder = lambda consulta, pagina: (
        fonte.registros.append(registro(59)) if pagina == 3 and len(fonte.registros) == 61 else None)
    rodar(tmp_path / "c", fonte, pdms=[500])  # nenhuma chave se repete; só o total denuncia
    assert fonte.pedidos == [("pdm-500", pagina) for pagina in (1, 2, 3, 1, 2, 3)]
    assert ponto(tmp_path / "c", "pdm-500")["total"] == len(gravados(tmp_path / "c", "pdm-500")) == 59


def test_registro_repetido_entre_paginas_recomeca_e_depois_desiste(tmp_path):
    fonte = Fonte()
    primeira = do_material(500)[0]
    fonte.mudar_corpo = lambda consulta, pagina, corpo: (
        {**corpo, "resultado": [primeira, *corpo["resultado"][1:]]} if pagina == 3 else corpo)
    with pytest.raises(coletar.FonteMudou, match="pdm-500"):
        rodar(tmp_path / "c", fonte, pdms=[500])
    assert len(fonte.pedidos) == 3 * (1 + coletar.REINICIOS_POR_CONSULTA)
    assert ponto(tmp_path / "c", "pdm-500")["concluida"] is False


def test_pagina_que_deixa_de_existir_recomeca_a_consulta(tmp_path):
    fonte = Fonte()
    fonte.falhas[("pdm-500", 3)] = [404]
    assert rodar(tmp_path / "c", fonte, pdms=[500])["concluida"] is True
    assert fonte.pedidos == [("pdm-500", pagina) for pagina in (1, 2, 3, 1, 2, 3)]
    fonte.falhas[("pdm-600", 1)] = [404]  # na primeira página não há o que recomeçar
    with pytest.raises(coletar.RespostaInesperada, match="404"):
        rodar(tmp_path / "c", fonte, pdms=[600])


def test_catalogo_em_varias_paginas_e_catalogo_que_muda(tmp_path):
    materiais = [{"codigoPdm": 1000 + i, "codigoClasse": 9999, "statusPdm": True} for i in range(45)]
    resumo = rodar(tmp_path / "c", Fonte(registros=[], materiais=materiais), classes=[9999])
    assert resumo["classes"]["9999"]["pdms"] == 45 and resumo["consultas_sem_registro"] == 45
    fonte = Fonte(registros=[], materiais=list(materiais))
    fonte.antes_de_responder = lambda consulta, pagina: fonte.materiais.append(
        {"codigoPdm": 2000, "codigoClasse": 9999, "statusPdm": True}) if pagina == 2 else None
    fonte.mudar_corpo = lambda consulta, pagina, corpo: corpo if pagina == 1 else {**corpo, "totalRegistros": 46, "totalPaginas": 3}
    with pytest.raises(coletar.FonteMudou, match="catálogo"):
        rodar(tmp_path / "d", fonte, classes=[9999])


@pytest.mark.parametrize("status", [400, 404, 422])
def test_pagina_do_catalogo_que_deixa_de_existir_para_e_a_retomada_le_a_classe_de_novo(tmp_path, status):
    materiais = [{"codigoPdm": 1000 + i, "codigoClasse": 9999, "statusPdm": True} for i in range(45)]
    fonte = Fonte(registros=[], materiais=materiais)
    fonte.falhas[("classe-9999", 2)] = [status]
    with pytest.raises(coletar.FonteMudou, match="catálogo"):
        rodar(tmp_path / "c", fonte, classes=[9999])
    assert fonte.pedidos == [("classe-9999", 1), ("classe-9999", 2)]
    assert json.loads((tmp_path / "c" / "estado.json").read_text(encoding="utf-8"))["classes"] == {}
    fonte.pedidos.clear()
    assert rodar(tmp_path / "c", fonte)["classes"]["9999"]["pdms"] == 45
    assert fonte.pedidos[:3] == [("classe-9999", 1), ("classe-9999", 2), ("classe-9999", 3)]


def test_material_repetido_entre_paginas_do_catalogo_para_mesmo_com_o_total_igual(tmp_path):
    fonte = Fonte(registros=[], materiais=[{"codigoPdm": 1000 + i, "codigoClasse": 9999, "statusPdm": True} for i in range(45)])

    def entra_um_e_sai_outro(consulta, pagina):
        if pagina == 2 and len(fonte.pedidos) == 2:  # tudo anda uma posição: o último da página 1 volta na 2
            fonte.materiais = [{"codigoPdm": 999, "codigoClasse": 9999, "statusPdm": True}, *fonte.materiais[:-1]]
    fonte.antes_de_responder = entra_um_e_sai_outro
    with pytest.raises(coletar.FonteMudou, match="catálogo"):
        rodar(tmp_path / "c", fonte, classes=[9999])
    assert rodar(tmp_path / "c", fonte)["classes"]["9999"]["pdms"] == 45


# ---------- contrato ----------

SEM_PRECO_NO_REGISTRO = {campo: valor for campo, valor in registro(25).items() if campo != "precoUnitario"}


@pytest.mark.parametrize("estragado,erro,trecho", [
    (registro(25, criterioJulgamento="9"), CriterioDesconhecido, "'9'"),
    (registro(25, criterioJulgamento=ficticio.NOMES_SECRETOS["pf"]), CriterioDesconhecido, "criterioJulgamento"),
    (registro(25, criterioJulgamento=None), CriterioDesconhecido, "criterioJulgamento"),
    (registro(25, precoUnitario="10,00"), precos.ContratoInvalido, "precoUnitario"),
    (registro(25, idCompraItem=ficticio.CPF), precos.ContratoInvalido, "idCompraItem"),
    ({**registro(25), "idItemCompra": ficticio.CPF}, precos.ContratoInvalido, "idItemCompra"),
    (SEM_PRECO_NO_REGISTRO, precos.ContratoInvalido, "precoUnitario"),        # campo que some não é preço vazio
    (registro(25, codigoPdm=501), precos.ContratoInvalido, "outra consulta"),  # a fonte devolveu o que não foi pedido
    ([ficticio.CPF], precos.ContratoInvalido, "não é um registro"),
])
def test_registro_fora_do_contrato_nao_deixa_a_pagina_ser_aceita(tmp_path, estragado, erro, trecho):
    fonte = Fonte()

    def estragar(consulta, pagina, corpo):
        if pagina == 2:
            corpo["resultado"][4] = estragado
        return corpo
    fonte.mudar_corpo = estragar
    with pytest.raises(erro) as parada:
        rodar(tmp_path / "c", fonte, pdms=[500, 600])
    mensagem = str(parada.value)
    assert trecho in mensagem and "pdm-500, página 2, registro 5" in mensagem
    assert not any(segredo in mensagem for segredo in SEGREDOS)
    assert parada.value.__suppress_context__  # o erro de origem pode citar o conteúdo
    feito = ponto(tmp_path / "c", "pdm-500")
    assert len(feito["paginas"]) == 1 and feito["concluida"] is False and len(gravados(tmp_path / "c", "pdm-500")) == 20
    assert not (tmp_path / "c" / "consultas" / "pdm-600.json").exists()
    fonte.mudar_corpo = lambda consulta, pagina, corpo: corpo
    fonte.pedidos.clear()
    assert rodar(tmp_path / "c", fonte)["concluida"] is True and fonte.pedidos[0] == ("pdm-500", 2)


@pytest.mark.parametrize("mudar", [
    lambda corpo: {**corpo, "totalRegistros": "58"}, lambda corpo: {**corpo, "totalRegistros": -1},
    lambda corpo: {**corpo, "totalPaginas": 9}, lambda corpo: {**corpo, "resultado": corpo["resultado"][:-1]},
    lambda corpo: {**corpo, "resultado": None}, lambda corpo: {"resultado": []}, lambda corpo: [corpo],
    lambda corpo: b"<html>manutencao</html>", lambda corpo: b"\xff\xfe",
    lambda corpo: json.dumps(corpo).replace("100.0", "NaN", 1).encode(),
    lambda corpo: json.dumps(corpo).replace('"BEL', '"\\ud800', 1).encode()])
def test_resposta_fora_do_formato_interrompe(tmp_path, mudar):
    fonte = Fonte()
    fonte.mudar_corpo = lambda consulta, pagina, corpo: mudar(corpo)
    with pytest.raises(precos.ContratoInvalido, match="pdm-500, página 1"):
        rodar(tmp_path / "c", fonte, pdms=[500])
    assert not (tmp_path / "c" / "consultas" / "pdm-500.jsonl").exists()


# ---------- pasta, cliente e registro ----------

@pytest.mark.parametrize("pasta", ["docs/coleta", "dados", "dados/cache", "dados/cache/x", "dados/cnpj/2026-11", "observatorio", "."])
def test_pasta_dentro_do_repositorio_so_em_dados_e_fora_do_cache(pasta):
    with pytest.raises(ValueError, match="pasta"):
        coletar.novo_coletor(RAIZ / pasta, transporte=Fonte())
    with pytest.raises(ValueError, match="pasta"):
        coletar.coletar(RAIZ / pasta, pdms=[500], coletor=object())


def test_cliente_segue_o_catalogo_e_nao_usa_o_cache_da_investigacao(tmp_path):
    esperas = []
    cliente = coletar.novo_coletor(tmp_path / "c", transporte=Fonte(), dormir=esperas.append)
    do_catalogo = coleta.carregar_catalogo()
    assert cliente.catalogo == do_catalogo and coletar.PASTA == RAIZ / "dados" / "coleta_fase1"
    coletar.coletar(tmp_path / "c", pdms=[500], coletor=cliente)
    assert len(esperas) == 2 and all(0 < espera <= do_catalogo["intervalo"] for espera in esperas)
    assert cliente.pasta.is_relative_to(tmp_path / "c")
    assert not list((tmp_path / "c").rglob("*.corpo"))  # a resposta bruta fica uma vez só, no JSONL


@pytest.mark.parametrize("teto", [0, -1, 10**6])
def test_teto_da_execucao_nao_passa_do_catalogo(tmp_path, teto):
    with pytest.raises(ValueError, match="teto"):
        coletar.novo_coletor(tmp_path / "c", teto=teto, transporte=Fonte())


def test_avisos_checkpoints_e_registro_de_chamadas_nao_tem_dado_de_fornecedor(tmp_path):
    linhas = []
    resumo = rodar(tmp_path / "c", Fonte(), avisar=linhas.append, classes=[7510, 8110])
    assert len(linhas) >= 5
    fora_do_bruto = [arquivo.read_text(encoding="utf-8") for arquivo in (tmp_path / "c").rglob("*")
                     if arquivo.is_file() and arquivo.suffix != ".jsonl" or arquivo.name == "_registro.jsonl"]
    assert len(fora_do_bruto) >= 5
    texto = "\n".join([*linhas, json.dumps(resumo, ensure_ascii=False), *fora_do_bruto]).upper()
    assert not [segredo for segredo in SEGREDOS if segredo in texto]
    assert ficticio.CPF in (tmp_path / "c" / "consultas" / "pdm-500.jsonl").read_text(encoding="utf-8")  # o bruto tem


# ---------- carga ----------

@pytest.fixture
def pronta(tmp_path) -> Path:
    rodar(tmp_path / "coleta", Fonte(), pdms=[500], codigos=[200])
    return tmp_path / "coleta"


def test_carga_traz_lotes_datas_e_totais_da_fonte(pronta):
    carga = coletar.carregar_carga(pronta)
    assert carga.lotes == [do_material(500), do_material(600)]
    assert (carga.totais_por_pdm, carga.totais_por_codigo) == ({"500": 58}, {200: 3})
    datas = [pagina["coletada_em"] for consulta in ("pdm-500", "codigo-200") for pagina in ponto(pronta, consulta)["paginas"]]
    assert (carga.coleta_inicio, carga.coleta_fim) == (min(datas), max(datas))


def test_carga_recusa_coleta_incompleta(tmp_path):
    with pytest.raises(coletar.ColetaIncompleta, match="não tem uma coleta"):
        coletar.carregar_carga(tmp_path)
    fonte = Fonte()
    with pytest.raises(coleta.TetoAtingido):
        rodar(tmp_path / "c", fonte, teto=2, pdms=[500, 600])
    with pytest.raises(coletar.ColetaIncompleta, match="0 de 2"):
        coletar.carregar_carga(tmp_path / "c")
    with pytest.raises(coleta.TetoAtingido):
        rodar(tmp_path / "c", fonte, teto=1)
    with pytest.raises(coletar.ColetaIncompleta, match="1 de 2"):
        coletar.carregar_carga(tmp_path / "c")


def test_carga_recusa_classe_ainda_sem_a_lista_de_materiais(tmp_path):
    fonte = Fonte()
    fonte.falhas[("classe-8110", 1)] = [500, 500, 500]
    with pytest.raises(coletar.RespostaInesperada):
        rodar(tmp_path / "c", fonte, classes=[8110])
    with pytest.raises(coletar.ColetaIncompleta, match="classe"):
        coletar.carregar_carga(tmp_path / "c")


def test_carga_recusa_coleta_sem_nenhum_registro(tmp_path):
    rodar(tmp_path / "c", Fonte(), pdms=[601])
    with pytest.raises(coletar.ColetaIncompleta, match="nenhum registro"):
        coletar.carregar_carga(tmp_path / "c")


def _sem_pdm_ativo() -> Fonte:
    return Fonte(materiais=[{**material, "statusPdm": False} for material in MATERIAIS])


def test_classe_sem_pdm_ativo_tem_as_datas_da_lista_de_materiais(tmp_path):
    resumo = rodar(tmp_path / "c", _sem_pdm_ativo(), classes=[8110])
    lida_em = ler(tmp_path / "c" / "estado.json")["classes"]["8110"]["coletada_em"]
    assert (resumo["concluida"], resumo["consultas"], resumo["registros"]) == (True, 0, 0)
    assert (resumo["coleta_inicio"], resumo["coleta_fim"]) == (lida_em, lida_em)


def test_datas_da_coleta_juntam_as_listas_de_materiais_e_as_consultas(tmp_path):
    rodar(tmp_path / "c", Fonte(), classes=[7510, 8110])
    estado = ler(tmp_path / "c" / "estado.json")
    estado["classes"]["7510"]["coletada_em"] = "2020-01-01T00:00:00Z"
    estado["classes"]["8110"]["coletada_em"] = "2099-01-01T00:00:00Z"
    gravar(tmp_path / "c" / "estado.json", estado)
    resumo = coletar.resumo_da_coleta(tmp_path / "c")
    assert (resumo["coleta_inicio"], resumo["coleta_fim"]) == ("2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z")


@pytest.mark.parametrize("quando", [None, 5])
def test_estado_sem_a_hora_da_lista_de_materiais_e_recusado(tmp_path, quando):
    rodar(tmp_path / "c", Fonte(), classes=[8110])
    estado = ler(tmp_path / "c" / "estado.json")
    estado["classes"]["8110"]["coletada_em"] = quando
    gravar(tmp_path / "c" / "estado.json", estado)
    with pytest.raises(coletar.ColetaCorrompida, match="estado"):
        coletar.resumo_da_coleta(tmp_path / "c")


@pytest.mark.parametrize("fonte", [lambda: Fonte(registros=[]), _sem_pdm_ativo], ids=["sem-registro", "sem-pdm-ativo"])
def test_coleta_vazia_so_e_carregada_com_permissao(tmp_path, fonte):
    rodar(tmp_path / "c", fonte(), classes=[8110])
    with pytest.raises(coletar.ColetaIncompleta, match="nenhum registro"):
        coletar.carregar_carga(tmp_path / "c")
    carga = coletar.carregar_carga(tmp_path / "c", permitir_vazia=True)
    assert carga.classes == {8110} and not any(carga.lotes)
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", quando) for quando in (carga.coleta_inicio, carga.coleta_fim))


def test_permitir_coleta_vazia_nao_aceita_coleta_incompleta(tmp_path):
    with pytest.raises(coleta.TetoAtingido):
        rodar(tmp_path / "c", Fonte(registros=[]), teto=1, classes=[8110])
    with pytest.raises(coletar.ColetaIncompleta, match="0 de 2"):
        coletar.carregar_carga(tmp_path / "c", permitir_vazia=True)


def _mudar_ponto(pasta, **campos):
    caminho = pasta / "consultas" / "pdm-500.json"
    caminho.write_text(json.dumps({**json.loads(caminho.read_text(encoding="utf-8")), **campos}), encoding="utf-8")


def _cortar_os_dois(pasta):
    """Tira a última página do JSONL e do checkpoint, que continua dizendo que a consulta terminou."""
    paginas = ponto(pasta, "pdm-500")["paginas"][:2]
    bruto = pasta / "consultas" / "pdm-500.jsonl"
    bruto.write_bytes(bruto.read_bytes()[:sum(pagina["bytes"] for pagina in paginas)])
    _mudar_ponto(pasta, paginas=paginas)


@pytest.mark.parametrize("estrago", [
    lambda c: (c / "consultas" / "pdm-500.jsonl").write_bytes(b"\n" + (c / "consultas" / "pdm-500.jsonl").read_bytes()[1:]),
    lambda c: (c / "consultas" / "pdm-500.jsonl").write_bytes((c / "consultas" / "pdm-500.jsonl").read_bytes()[:-1]),
    lambda c: (c / "consultas" / "pdm-500.jsonl").write_bytes((c / "consultas" / "pdm-500.jsonl").read_bytes() + b"{}\n"),
    lambda c: (c / "consultas" / "pdm-500.jsonl").unlink(),
    lambda c: (c / "consultas" / "pdm-500.json").write_text("{", encoding="utf-8"),
    lambda c: (c / "estado.json").write_text("[]", encoding="utf-8"),
    lambda c: _mudar_ponto(c, total=59),
    lambda c: _mudar_ponto(c, codigo=501),
    lambda c: _mudar_ponto(c, paginas=ponto(c, "pdm-500")["paginas"][:2]),
    _cortar_os_dois,
], ids=["byte", "cortado", "sobra", "sem-jsonl", "checkpoint", "estado", "total", "outra-consulta", "pagina-a-menos",
        "pagina-a-menos-nos-dois"])
def test_carga_recusa_coleta_corrompida(pronta, estrago):
    estrago(pronta)
    with pytest.raises(coletar.ColetaCorrompida):
        coletar.carregar_carga(pronta)


@pytest.mark.parametrize("versao", [True, 1.0, 2, "1", None])
def test_versao_do_checkpoint_e_do_estado_tem_de_ser_o_inteiro(pronta, versao):
    """Em Python, True e 1.0 são iguais a 1, mas o programa nunca grava assim."""
    certo = ler(pronta / "consultas" / "pdm-500.json")["versao"]
    _mudar_ponto(pronta, versao=versao)
    with pytest.raises(coletar.ColetaCorrompida, match="checkpoint de pdm-500"):
        coletar.carregar_carga(pronta)
    _mudar_ponto(pronta, versao=certo)
    coletar.carregar_carga(pronta)
    gravar(pronta / "estado.json", {**ler(pronta / "estado.json"), "versao": versao})
    with pytest.raises(coletar.ColetaCorrompida, match="estado"):
        coletar.carregar_carga(pronta)


# ---------- geração a partir da coleta ----------

def test_geracao_completa_a_partir_da_coleta(pronta, tmp_path):
    carga = coletar.carregar_carga(pronta)
    medidas = gerar.gerar(carga, ficticio.cadastro(), tmp_path / "site")
    assert (medidas["registros"], medidas["pdms_conciliados"], medidas["conciliacao"]["fechou"]) == (61, 2, True)
    assert medidas["coleta_fim"] == carga.coleta_fim
    pagina = (tmp_path / "site" / "material" / "500.html").read_text(encoding="utf-8")
    assert "Carga parcial" not in pagina and f"CNPJ {site.cnpj(ficticio.DISTRIBUIDORA)}</a>" in pagina


def test_consultas_que_se_cruzam_contam_cada_registro_uma_vez(tmp_path):
    rodar(tmp_path / "c", Fonte(), pdms=[500], codigos=[100])
    medidas = gerar.gerar(coletar.carregar_carga(tmp_path / "c"), ficticio.cadastro(), tmp_path / "site")
    assert (medidas["registros"], medidas["conciliacao"]["linhas_lidas"], medidas["conciliacao"]["repetidas"]) == (58, 116, 58)


def _textos(pasta: Path) -> str:
    return "\n".join(str(pq.ParquetFile(a).read().to_pylist()) if a.suffix == ".parquet" else ficticio.texto_do_arquivo(a)
                     for a in pasta.rglob("*") if a.is_file())


def test_gerar_com_coleta_e_sem_cadastro_mascara_todos(pronta, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda *_: pytest.fail("não era para ler o cadastro"))
    monkeypatch.setattr(gerar, "carga_do_cache", lambda: pytest.fail("não era para ler o cache"))
    assert gerar.main(["--coleta", str(pronta), "--sem-cadastro", "--saida", str(tmp_path / "site")]) == 0
    medidas = json.loads(capsys.readouterr().out)
    assert medidas["registros"] == 61 and p.PESSOA_JURIDICA not in medidas["registros_por_classe_de_fornecedor"]
    texto = _textos(tmp_path / "site").upper()
    assert not [segredo for segredo in SEGREDOS if segredo in texto and segredo != "HIDDEN"]  # hidden é atributo do HTML


def test_gerar_com_coleta_fora_do_cruzamento_pede_o_cruzamento(pronta, tmp_path, monkeypatch):
    partes = {m16.CONFERENCIA: {"interesse": []}, m16.SOCIOS: {"interesse": []}, m15.MANIFESTO: {}}
    monkeypatch.setattr(m15, "_ler_json", lambda caminho, passo: partes[caminho])
    with pytest.raises(fornecedores.CruzamentoIncompleto):
        gerar.main(["--coleta", str(pronta), "--saida", str(tmp_path / "site")])
    assert not (tmp_path / "site").exists()


def test_cadastro_da_investigacao_tambem_precisa_cobrir_as_classes_mantidas(monkeypatch):
    cruzados = {"interesse": ["33444555"], "natureza": {}, "opcao_mei": {}, "basicos_repetidos_em_empresas": [], "contagem": {}}
    monkeypatch.setattr(m15, "_ler_json", lambda caminho, passo: cruzados)
    da_carga = {1: ficticio.registro(1)}
    assert fornecedores.cadastro_local(da_carga, frozenset({"33444555"})).mes == "2026-11"
    with pytest.raises(fornecedores.CruzamentoIncompleto, match="--cnpj"):
        fornecedores.cadastro_local(da_carga, frozenset({"22333444"}))


def test_gerar_sem_opcao_nova_continua_no_cache_com_cadastro(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(gerar, "carga_do_cache", ficticio.carga)
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda *_: ficticio.cadastro())
    assert gerar.main(["--saida", str(tmp_path / "site")]) == 0
    medidas = json.loads(capsys.readouterr().out)
    assert medidas["registros_por_classe_de_fornecedor"][p.PESSOA_JURIDICA] > 0 and medidas["cadastro_do_cnpj"] == "2026-11"


# ---------- anexos de versão ----------

@pytest.fixture(scope="module")
def modelo(tmp_path_factory) -> tuple[Path, exportar.Tratados]:
    pasta = tmp_path_factory.mktemp("modelo") / "site"
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), pasta)
    return pasta, exportar.tratar(ficticio.carga(), ficticio.cadastro())


@pytest.fixture
def publicado(modelo, tmp_path) -> Path:
    return Path(shutil.copytree(modelo[0], tmp_path / "site"))


@pytest.fixture
def tratados(modelo) -> exportar.Tratados:
    return modelo[1]


@pytest.fixture
def anexos(publicado, tratados, tmp_path) -> Path:
    coletar.preparar_release(publicado, tmp_path / "anexos", tratados)
    return tmp_path / "anexos"


PARQUETS = {"classe-7510-2026.parquet", "classe-7510-sem-data.parquet", "classe-8110-2025.parquet"}


def ler(caminho: Path) -> dict:
    return json.loads(caminho.read_text(encoding="utf-8"))


def gravar(caminho: Path, conteudo) -> None:
    caminho.write_text(json.dumps(conteudo, ensure_ascii=False), encoding="utf-8")


def sha(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def test_release_leva_so_o_que_ja_esta_mascarado(publicado, tratados, tmp_path):
    (publicado / "bruto.jsonl").write_text(ficticio.CPF, encoding="utf-8")
    indice = coletar.preparar_release(publicado, tmp_path / "anexos", tratados)
    pasta = tmp_path / "anexos"
    # Anexo de versão não tem pasta: a classe e o ano vão no nome.
    assert {arquivo.name for arquivo in pasta.iterdir()} == PARQUETS | {
        "manifesto.json", "conciliacao.json", "novidades.json", "release-manifesto.json", "acervo-complemento.parquet", "acervo-classes.json"}
    assert indice == ler(pasta / "release-manifesto.json")
    assert {a["arquivo"]: a["origem"] for a in indice["arquivos"]}["classe-7510-2026.parquet"] == "dados/parquet/classe-7510/2026.parquet"
    for arquivo in indice["arquivos"]:
        if arquivo["origem"] not in coletar.SO_NA_VERSAO:
            assert (pasta / arquivo["arquivo"]).read_bytes() == (publicado / arquivo["origem"]).read_bytes()
        assert (arquivo["bytes"], arquivo["sha256"]) == ((pasta / arquivo["arquivo"]).stat().st_size, sha(pasta / arquivo["arquivo"]))
    assert (indice["registros"], indice["coleta_fim"], indice["cadastro_do_cnpj"]) == (61, "2026-11-13T04:14:12Z", "2026-11")
    assert coletar.verificar_release(pasta) == indice


def test_release_recusa_conciliacao_aberta(publicado, tratados, tmp_path):
    caminho, manifesto = publicado / "dados" / "conciliacao.json", ler(publicado / "dados" / "manifesto.json")
    for mudanca in ({"fechou": False}, {"por_pdm": [{**linha, "fechou": False} for linha in ler(caminho)["por_pdm"]]}):
        gravar(caminho, {**ler(caminho), **mudanca})
        for arquivo in manifesto["arquivos"]:  # manifesto refeito: quem recusa é a conciliação, não o SHA-256
            if arquivo["arquivo"] == "dados/conciliacao.json":
                arquivo.update(sha256=sha(caminho), bytes=caminho.stat().st_size)
        gravar(publicado / "dados" / "manifesto.json", manifesto)
        with pytest.raises(exportar.ConciliacaoAberta):
            coletar.preparar_release(publicado, tmp_path / "anexos", tratados)
        assert not (tmp_path / "anexos").exists()


@pytest.mark.parametrize("estrago", [
    lambda s: (s / "dados/parquet/classe-7510/2026.parquet").write_bytes((s / "dados/parquet/classe-8110/2025.parquet").read_bytes()),
    lambda s: (s / "dados/conciliacao.json").write_text((s / "dados/conciliacao.json").read_text(encoding="utf-8") + " ", encoding="utf-8"),
    lambda s: (s / "dados/parquet/classe-8110/2025.parquet").unlink(),
    lambda s: shutil.copy(s / "dados/parquet/classe-8110/2025.parquet", s / "dados/parquet/classe-8110/2024.parquet"),
    lambda s: (s / "dados/parquet/bruto.csv").write_text("x", encoding="utf-8"),
    lambda s: (s / "dados/manifesto.json").unlink(),
    lambda s: (s / "dados/manifesto.json").write_text("{", encoding="utf-8"),
], ids=["parquet-trocado", "conciliacao-mudada", "falta", "sobra", "outro-formato", "sem-manifesto", "manifesto-quebrado"])
def test_release_recusa_site_que_nao_bate_com_o_manifesto(publicado, tratados, tmp_path, estrago):
    estrago(publicado)
    with pytest.raises(coletar.ReleaseInvalido):
        coletar.preparar_release(publicado, tmp_path / "anexos", tratados)
    assert [caminho.name for caminho in tmp_path.iterdir()] == ["site"]


def _trocar_valor(caminho: Path, chave: int, **campos) -> None:
    """Regrava o Parquet com outro conteúdo numa linha, mantendo o esquema."""
    linhas = pq.ParquetFile(caminho).read().to_pylist()
    next(linha for linha in linhas if linha["registro"] == chave).update(campos)
    pq.write_table(exportar.pa.Table.from_pylist(linhas, schema=exportar.ESQUEMA), caminho)


def _refazer_manifesto(publicado: Path) -> None:
    manifesto = ler(publicado / "dados" / "manifesto.json")
    for arquivo in manifesto["arquivos"]:
        caminho = publicado / arquivo["arquivo"]
        arquivo.update(sha256=sha(caminho), bytes=caminho.stat().st_size)
    gravar(publicado / "dados" / "manifesto.json", manifesto)


def test_release_recusa_vazamento_mesmo_com_o_manifesto_certo(publicado, tratados, tmp_path):
    _trocar_valor(publicado / "dados/parquet/classe-7510/2026.parquet", 1, marca=ficticio.NOMES_SECRETOS["mei"])
    _refazer_manifesto(publicado)
    with pytest.raises(exportar.DadoPessoalNaSaida) as erro:
        coletar.preparar_release(publicado, tmp_path / "anexos", tratados)
    assert "classe-7510-2026.parquet" in str(erro.value) and "OCULTO" not in str(erro.value)
    assert [caminho.name for caminho in tmp_path.iterdir()] == ["site"]


def test_release_nao_escreve_por_cima(publicado, tratados, tmp_path):
    (tmp_path / "anexos").mkdir()
    (tmp_path / "anexos" / "meu.txt").write_text("importante", encoding="utf-8")
    with pytest.raises(coletar.ReleaseInvalido, match="vazia"):
        coletar.preparar_release(publicado, tmp_path / "anexos", tratados)
    assert (tmp_path / "anexos" / "meu.txt").read_text(encoding="utf-8") == "importante"


def _destino_recusado(publicado: Path, destino: Path, tratados: exportar.Tratados, motivo: str) -> None:
    """A recusa vem antes de qualquer escrita: nada muda ao lado do site nem dentro dele."""
    antes = sorted(publicado.parent.rglob("*"))
    with pytest.raises(coletar.ReleaseInvalido, match=motivo):
        coletar.preparar_release(publicado, destino, tratados)
    assert sorted(publicado.parent.rglob("*")) == antes


def test_release_recusa_destino_misturado_com_o_site(publicado, tratados, tmp_path, monkeypatch):
    (publicado / "vazia").mkdir()
    monkeypatch.chdir(publicado)
    for destino in (publicado, publicado / "anexos", publicado / "vazia", publicado / "a" / "b", tmp_path, Path("."), Path("anexos")):
        _destino_recusado(publicado, destino, tratados, "pasta do site")
    _destino_recusado(Path("."), publicado / "anexos", tratados, "pasta do site")


def test_release_recusa_destino_que_contem_o_repositorio(publicado, tratados, tmp_path, monkeypatch):
    repositorio = tmp_path / "pai" / "repositorio"
    (repositorio / "dados").mkdir(parents=True)
    monkeypatch.setattr(coletar, "RAIZ", repositorio)
    for destino in (repositorio, repositorio.parent, repositorio / "dados"):
        _destino_recusado(publicado, destino, tratados, "repositório")
    coletar.preparar_release(publicado, repositorio / "build" / "release", tratados)  # dentro dele é o caso normal
    assert coletar.verificar_release(repositorio / "build" / "release")["registros"] == 61


@pytest.mark.parametrize("alvo", ["vazia", "ausente"])
def test_release_recusa_link_no_destino(publicado, tratados, tmp_path, fazer_link, alvo):
    (tmp_path / "vazia").mkdir()
    fazer_link(tmp_path / "anexos", tmp_path / alvo)
    _destino_recusado(publicado, tmp_path / "anexos", tratados, "link")


def test_release_recusa_juncao_no_destino(publicado, tratados, tmp_path, fazer_juncao):
    (tmp_path / "vazia").mkdir()
    fazer_juncao(tmp_path / "anexos", tmp_path / "vazia")
    _destino_recusado(publicado, tmp_path / "anexos", tratados, "link")


def test_release_recusa_a_raiz_do_disco(publicado, tratados, tmp_path, monkeypatch):
    raiz = Path(tmp_path.anchor)
    _destino_recusado(publicado, raiz, tratados, "raiz do disco")
    monkeypatch.chdir(raiz)
    _destino_recusado(publicado, Path("."), tratados, "raiz do disco")


def test_release_na_pasta_atual(publicado, tratados, tmp_path, monkeypatch):
    """Com arquivos, é recusada. Vazia, serve, menos no Windows, que não deixa apagar a pasta atual de um processo."""
    atual = tmp_path / "atual"
    atual.mkdir()
    monkeypatch.chdir(atual)
    if os.name == "nt":
        with pytest.raises(PermissionError):
            coletar.preparar_release(publicado, Path("."), tratados)
        assert not list(atual.iterdir())
    else:
        coletar.preparar_release(publicado, Path("."), tratados)
        assert coletar.verificar_release(atual)["registros"] == 61
        monkeypatch.chdir(atual)  # a pasta foi trocada por outra de mesmo nome
    (atual / "meu.txt").write_text("importante", encoding="utf-8")
    _destino_recusado(publicado, Path("."), tratados, "vazia")
    assert sorted(caminho.name for caminho in tmp_path.iterdir()) == ["atual", "site"]


def test_comando_de_release_com_destino_dentro_do_site_termina_com_mensagem(pronta, tmp_path, capsys):
    site, da_coleta = tmp_path / "site", ["--coleta", str(pronta), "--sem-cadastro"]
    assert gerar.main([*da_coleta, "--saida", str(site)]) == 0
    assert coletar.main(["preparar-release", "--site", str(site), "--destino", str(site / "anexos"), *da_coleta]) == coletar.SAIDA_ERRO
    assert "pasta do site" in capsys.readouterr().err and not (site / "anexos").exists()


@pytest.mark.parametrize("limite,valor", [("ANEXOS_POR_VERSAO", 5), ("BYTES_POR_ANEXO", 1000)])
def test_release_respeita_os_limites_de_anexo(publicado, tratados, tmp_path, monkeypatch, limite, valor):
    assert (coletar.ANEXOS_POR_VERSAO, coletar.BYTES_POR_ANEXO) == (1000, 2 * 1024**3)
    monkeypatch.setattr(coletar, limite, valor)
    with pytest.raises(coletar.ReleaseInvalido, match="limite"):
        coletar.preparar_release(publicado, tmp_path / "anexos", tratados)


# ---------- verificação ----------

def _virar_byte(caminho: Path) -> None:
    conteudo = bytearray(caminho.read_bytes())
    conteudo[len(conteudo) // 2] ^= 1
    caminho.write_bytes(bytes(conteudo))


def _indice_com(pasta: Path, **campos) -> None:
    gravar(pasta / "release-manifesto.json", {**ler(pasta / "release-manifesto.json"), **campos})


@pytest.mark.parametrize("estrago", [
    lambda a: _virar_byte(a / "classe-7510-2026.parquet"),
    lambda a: _virar_byte(a / "manifesto.json"),
    lambda a: (a / "extra.txt").write_text("x", encoding="utf-8"),
    lambda a: (a / "pasta").mkdir(),
    lambda a: (a / "classe-8110-2025.parquet").unlink(),
    lambda a: (a / "release-manifesto.json").unlink(),
    lambda a: (a / "release-manifesto.json").write_text("[]", encoding="utf-8"),
    lambda a: _indice_com(a, arquivos=ler(a / "release-manifesto.json")["arquivos"] * 2),
    lambda a: _indice_com(a, arquivos=[{**ler(a / "release-manifesto.json")["arquivos"][0], "arquivo": "../site/index.html"}]),
    lambda a: _indice_com(a, registros=60),
], ids=["byte", "byte-no-manifesto", "extra", "pasta", "falta", "sem-indice", "indice-quebrado", "repetido", "fora-da-pasta", "registros"])
def test_verificacao_pega_release_adulterado(anexos, estrago):
    estrago(anexos)
    with pytest.raises(coletar.ReleaseInvalido):
        coletar.verificar_release(anexos)


@pytest.mark.parametrize("versao", [True, 1.0, float(coletar.VERSAO_DO_INDICE), str(coletar.VERSAO_DO_INDICE), None])
def test_versao_do_indice_tem_de_ser_o_inteiro(anexos, versao):
    _indice_com(anexos, versao=versao)
    with pytest.raises(coletar.ReleaseInvalido, match="não é do formato"):
        coletar.verificar_release(anexos)


def _refazer_indices(anexos: Path) -> None:
    """Refaz os SHA-256 do manifesto e do índice, como faria quem mudou um arquivo de propósito."""
    indice, manifesto = ler(anexos / "release-manifesto.json"), ler(anexos / "manifesto.json")
    por_origem = {arquivo["origem"]: anexos / arquivo["arquivo"] for arquivo in indice["arquivos"]}
    for arquivo in manifesto["arquivos"]:
        if arquivo["arquivo"] in por_origem:
            caminho = por_origem[arquivo["arquivo"]]
            arquivo.update(sha256=sha(caminho), bytes=caminho.stat().st_size)
    gravar(anexos / "manifesto.json", manifesto)
    for arquivo in indice["arquivos"]:
        arquivo.update(sha256=sha(anexos / arquivo["arquivo"]), bytes=(anexos / arquivo["arquivo"]).stat().st_size)
    gravar(anexos / "release-manifesto.json", indice)


def test_indices_refeitos_sem_mudanca_continuam_validos(anexos):
    _refazer_indices(anexos)
    assert coletar.verificar_release(anexos)["registros"] == 61


@pytest.mark.parametrize("campos,erro", [
    ({"marca": ficticio.CPF}, exportar.DadoPessoalNaSaida),
    ({"fornecedor_classe": p.PESSOA_FISICA}, exportar.DadoPessoalNaSaida),              # classe mascarada com nome e CNPJ
    ({"fornecedor_nome": "33.444.555 FULANA DE EXEMPLO"}, exportar.DadoPessoalNaSaida),  # forma de firma individual
    ({"fornecedor_documento": "33444555000100"}, exportar.DadoPessoalNaSaida),          # não é CNPJ válido
    ({"fornecedor_documento": site.cnpj(ficticio.DISTRIBUIDORA)}, exportar.DadoPessoalNaSaida),  # com pontuação
    ({"fornecedor_documento": "12abc34501de35"}, exportar.DadoPessoalNaSaida),          # válido, mas em minúsculas
    ({"fornecedor_nome": "   "}, exportar.DadoPessoalNaSaida),
    ({"fornecedor_nome": None}, exportar.DadoPessoalNaSaida),
    ({"fornecedor_classe": "outra classe", "fornecedor_nome": None, "fornecedor_documento": None}, exportar.DadoPessoalNaSaida),
    ({"preco": 1.0}, exportar.ConciliacaoAberta),
    ({"registro": 2}, exportar.ConciliacaoAberta),
])
def test_verificacao_confere_o_conteudo_e_nao_so_o_hash(anexos, campos, erro):
    _trocar_valor(anexos / "classe-7510-2026.parquet", 1, **campos)
    _refazer_indices(anexos)
    with pytest.raises(erro) as parada:
        coletar.verificar_release(anexos)
    assert ficticio.CPF not in str(parada.value) and "FULANA" not in str(parada.value)


def test_verificacao_aceita_cnpj_alfanumerico_em_maiusculas(anexos):
    _trocar_valor(anexos / "classe-7510-2026.parquet", 1, fornecedor_documento="12ABC34501DE35")
    _refazer_indices(anexos)
    assert coletar.verificar_release(anexos)["registros"] == 61


TRES_LETRAS, FILIAL_DE_TRES_LETRAS = ficticio.cnpj("ABC123450001"), ficticio.cnpj("ABC123450002")
MASCARADO_DE_TRES_LETRAS = ficticio.cnpj("XYZ987650001")  # limitada de um sócio só


@pytest.fixture
def anexos_com_tres_letras(tmp_path) -> Path:
    """Site e versão com um CNPJ de três letras e onze algarismos entre os que aparecem, e outro entre os mascarados."""
    visivel, oculta = {"nomeFornecedor": "EMPRESA VISIVEL LTDA"}, {"niFornecedor": MASCARADO_DE_TRES_LETRAS, "nomeFornecedor": "OFICINA RESERVADA LTDA"}
    registros = [*(registro(chave) for chave in range(1, 21)), *(registro(chave, niFornecedor=TRES_LETRAS, **visivel) for chave in range(21, 31)),
                 registro(31, niFornecedor=FILIAL_DE_TRES_LETRAS, **visivel), registro(32, niFornecedor=TRES_LETRAS, marca=TRES_LETRAS, **visivel),
                 registro(33, **oculta), registro(34, marca=MASCARADO_DE_TRES_LETRAS)]
    carga = exportar.Carga([registros], "2026-11-13T04:06:22Z", "2026-11-13T04:14:12Z")
    cadastro = fornecedores.CadastroDoMes(
        mes="2026-11", natureza={**ficticio.NATUREZA, "ABC12345": "2062", "XYZ98765": "2062"},
        socios={**ficticio.SOCIOS, "ABC12345": [2, "2"], "XYZ98765": [1, "2"]},
        ler_razoes_sociais=lambda basicos: ficticio.razoes(
            {b: nome for b, nome in {**ficticio.RAZOES_SOCIAIS, "ABC12345": "EMPRESA VISIVEL LTDA"}.items() if b in basicos}))
    gerar.gerar(carga, cadastro, tmp_path / "site", url_base="https://exemplo.org/observatorio")
    coletar.preparar_release(tmp_path / "site", tmp_path / "anexos", gerar.tratar(carga, cadastro))
    return tmp_path / "anexos"


def test_geracao_e_versao_com_cnpj_de_tres_letras_e_onze_algarismos(anexos_com_tres_letras, tmp_path):
    pasta = tmp_path / "site"
    for documento in (TRES_LETRAS, FILIAL_DE_TRES_LETRAS):
        assert (pasta / "fornecedor" / f"{documento}.html").is_file()
    textos = {sufixo: [texto for arquivo in pasta.rglob(f"*{sufixo}") for texto in exportar.textos_do_arquivo(arquivo)]
              for sufixo in (".html", ".json", ".csv", ".parquet")}
    for sufixo, trechos in textos.items():
        assert any(TRES_LETRAS in trecho for trecho in trechos), sufixo
        assert not any(MASCARADO_DE_TRES_LETRAS in trecho or "RESERVADA" in trecho for trecho in trechos), sufixo
    assert coletar.verificar_release(anexos_com_tres_letras)["registros"] == 34
    assert fornecedores.basicos_com_nome(coletar.carregar_base(anexos_com_tres_letras).linhas) == {"ABC12345", "33444555"}


@pytest.mark.parametrize("marca", ["CPF12345678909", "CPF12345678909ME", "ABC12345678909", MASCARADO_DE_TRES_LETRAS])
def test_verificacao_so_aceita_onze_algarismos_no_cnpj_de_quem_aparece_na_versao(anexos_com_tres_letras, marca):
    _trocar_valor(anexos_com_tres_letras / "classe-7510-2026.parquet", 1, marca=marca)
    _refazer_indices(anexos_com_tres_letras)
    with pytest.raises(exportar.DadoPessoalNaSaida) as parada:
        coletar.verificar_release(anexos_com_tres_letras)
    assert marca not in str(parada.value)


def test_verificacao_recusa_coluna_a_mais(anexos):
    caminho = anexos / "classe-8110-2025.parquet"
    tabela = pq.ParquetFile(caminho).read()
    pq.write_table(tabela.append_column("nome_do_fornecedor_bruto", tabela.column("marca")), caminho)
    _refazer_indices(anexos)
    with pytest.raises(coletar.ReleaseInvalido, match="colunas"):
        coletar.verificar_release(anexos)


def test_verificacao_recusa_conciliacao_aberta(anexos):
    gravar(anexos / "conciliacao.json", {**ler(anexos / "conciliacao.json"), "fechou": False})
    _refazer_indices(anexos)
    with pytest.raises(exportar.ConciliacaoAberta):
        coletar.verificar_release(anexos)


# ---------- linha de comando ----------

@pytest.fixture
def linha_de_comando(monkeypatch):
    fonte = Fonte()
    monkeypatch.setattr(coletar, "transporte_urllib", fonte)
    monkeypatch.setattr(coletar.time, "sleep", lambda segundos: None)
    return fonte


def test_comando_coletar_imprime_so_o_resumo(tmp_path, capsys, linha_de_comando):
    assert coletar.main(["coletar", "--pasta", str(tmp_path / "c"), "--pdm", "500", "600", "--codigo", "200"]) == 0
    saida = capsys.readouterr()
    resumo = json.loads(saida.out)
    assert (resumo["concluida"], resumo["consultas"], resumo["registros"], resumo["requisicoes"]) == (True, 3, 64, 5)
    assert not [segredo for segredo in SEGREDOS if segredo in (saida.out + saida.err).upper()]


@pytest.mark.parametrize("falhas,codigo,trecho", [
    ([500, 500, 500], coletar.SAIDA_RETOMAVEL, "mesmo comando"),
    ([KeyboardInterrupt()], coletar.SAIDA_RETOMAVEL, "mesmo comando"),
    ([429, 429, 429], coletar.SAIDA_ERRO, "bloque"),
])
def test_comando_interrompido_diz_como_seguir(tmp_path, capsys, linha_de_comando, falhas, codigo, trecho):
    linha_de_comando.falhas[("pdm-500", 2)] = falhas
    argumentos = ["coletar", "--pasta", str(tmp_path / "c"), "--pdm", "500"]
    assert coletar.main(argumentos) == codigo
    assert trecho in capsys.readouterr().err


def test_comando_com_teto_termina_retomavel_e_conclui_na_segunda_vez(tmp_path, capsys, linha_de_comando):
    argumentos = ["coletar", "--pasta", str(tmp_path / "c"), "--pdm", "500", "--teto", "2"]
    assert [coletar.main(argumentos), coletar.main(argumentos)] == [coletar.SAIDA_RETOMAVEL, 0]
    assert json.loads(capsys.readouterr().out)["requisicoes"] == 3


def test_comando_com_contrato_quebrado_nao_mostra_o_conteudo(tmp_path, capsys, linha_de_comando):
    linha_de_comando.registros[0] = registro(1, criterioJulgamento=ficticio.NOMES_SECRETOS["pf"])
    assert coletar.main(["coletar", "--pasta", str(tmp_path / "c"), "--pdm", "500"]) == coletar.SAIDA_ERRO
    saida = capsys.readouterr()
    assert "criterioJulgamento" in saida.err and "SECRETA" not in (saida.err + saida.out).upper()


def test_comandos_de_release_de_ponta_a_ponta(pronta, tmp_path, capsys):
    site, anexos = str(tmp_path / "site"), str(tmp_path / "anexos")
    gerar.main(["--coleta", str(pronta), "--sem-cadastro", "--saida", site])
    da_coleta = ["--coleta", str(pronta), "--sem-cadastro"]
    assert coletar.main(["preparar-release", "--site", site, "--destino", anexos, *da_coleta]) == 0
    assert coletar.main(["verificar-release", anexos]) == 0
    _virar_byte(Path(anexos) / "classe-7510-2026.parquet")
    capsys.readouterr()
    assert coletar.main(["verificar-release", anexos]) == coletar.SAIDA_ERRO
    assert "classe-7510-2026.parquet" in capsys.readouterr().err


def test_comando_de_release_recusa_site_de_outra_carga(pronta, publicado, tmp_path, capsys):
    argumentos = ["preparar-release", "--site", str(publicado), "--destino", str(tmp_path / "anexos"), "--coleta", str(pronta),
                  "--sem-cadastro"]
    assert coletar.main(argumentos) == coletar.SAIDA_ERRO
    assert "outra carga" in capsys.readouterr().err and not (tmp_path / "anexos").exists()


# ---------- regras de todos os fluxos do repositório ----------

FLUXOS = sorted((RAIZ / ".github" / "workflows").iterdir())
FLUXO = RAIZ / ".github" / "workflows" / "ci.yml"
PUBLICACAO = RAIZ / ".github" / "workflows" / "publicar.yml"
MENSAL = RAIZ / ".github" / "workflows" / "mensal.yml"
DO_REPOSITORIO = "./.github/workflows/publicar.yml"  # o único fluxo que outro pode chamar, sempre o do mesmo commit
# As únicas ações aceitas. A de cache fica de fora: a coleta bruta tem CPF e não pode ir para um cache compartilhado.
ACOES = {
    "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1 # v7",
    "actions/setup-python": "6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7",
    "actions/upload-pages-artifact": "184611a949513b20f61dfa428290541c8711cfdf # v5",
    "actions/deploy-pages": "368f82528645a54fb793d4d04e342629a3f51346 # v5",
    "actions/upload-artifact": "cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7",
    "actions/download-artifact": "9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8"}
CHECKOUT_SEM_CREDENCIAL = re.compile(r"uses: actions/checkout@.*\n +with:\n(?: +(?!- ).*\n)*? +persist-credentials: false$", re.MULTILINE)


def _sem_comentarios(texto: str) -> str:
    return "\n".join(linha for linha in texto.split("\n") if not linha.lstrip().startswith("#"))


def _blocos_run(texto: str) -> list[str]:
    """O comando de cada `run:`, escrito na mesma linha ou num bloco recuado."""
    linhas, blocos = texto.split("\n"), []
    for i, linha in enumerate(linhas):
        if achado := re.match(r"( *(?:- )?)run:(.*)", linha):
            bloco = [achado[2].strip().removeprefix("|")]
            for seguinte in linhas[i + 1:]:
                if seguinte.strip() and len(seguinte) - len(seguinte.lstrip()) <= len(achado[1]):
                    break
                bloco.append(seguinte.strip())
            blocos.append("\n".join(bloco).strip())
    return blocos


def _problemas(texto: str) -> set[str]:
    """As regras de segurança que o fluxo descumpre. Elas valem para qualquer arquivo de `.github/workflows/`."""
    codigo = _sem_comentarios(texto)
    # Os comandos vêm do texto inteiro: o runner troca a expressão até num comentário dentro do bloco.
    usos, blocos = re.findall(r"uses: *(.*)", codigo), _blocos_run(texto)
    regras = {
        "permissão do topo": re.findall(r"^permissions:.*(?:\n +.*)*", codigo, re.MULTILINE) == ["permissions:\n  contents: read"],
        "gatilho ou segredo": not re.search(r"pull_request_target|workflow_run|issue_comment|write-all|\bsecrets\b", codigo),
        "ação sem hash conhecido": all(uso == DO_REPOSITORIO or uso.partition("@")[2] == ACOES.get(uso.partition("@")[0]) for uso in usos),
        "interpolação em comando": not any("${{" in bloco for bloco in blocos),
        "credencial no checkout": codigo.count("actions/checkout@") == len(CHECKOUT_SEM_CREDENCIAL.findall(codigo)),
        "falha ignorada": not re.search(r"continue-on-error|\|\| *(?:true|:)|always\(|failure\(|cancelled\(", codigo),
        "caminho fora de build": set(re.findall(r"""(?<![\w-])path["']?: *(.*)""", codigo)) <= {"build/site", "build/release"},
        # Uma chave escrita de outro jeito escaparia das buscas acima.
        "chave fora do formato": len(re.findall(r"""\buses["']?\s*:""", codigo)) == len(usos)
                                 and len(re.findall(r"""\brun["']?\s*:""", codigo)) == len(blocos),
        "fim de linha": "\r" not in texto}
    return {regra for regra, cumprida in regras.items() if not cumprida}


def _ler_fluxo(caminho: Path) -> str:
    return caminho.read_bytes().decode("utf-8")  # read_text trocaria o fim de linha


@pytest.mark.parametrize("fluxo", FLUXOS, ids=lambda caminho: caminho.name)
def test_todo_fluxo_segue_as_regras_de_seguranca(fluxo):
    assert _problemas(_ler_fluxo(fluxo)) == set()


def test_os_tres_fluxos_estao_entre_os_conferidos():
    assert {FLUXO, PUBLICACAO, MENSAL} <= set(FLUXOS)


@pytest.mark.parametrize("certo,errado,regra", [
    ("permissions:\n  contents: read\n\nconc", "permissions:\n  contents: write\n\nconc", "permissão do topo"),
    ("permissions:\n  contents: read\n\nconc", "permissions: {}\n\nconc", "permissão do topo"),
    ("\npermissions:\n  contents: read\n\nconc", "\nconc", "permissão do topo"),
    ("  workflow_dispatch:", "  pull_request_target:\n  workflow_dispatch:", "gatilho ou segredo"),
    ("  workflow_dispatch:", "  issue_comment:\n  workflow_dispatch:", "gatilho ou segredo"),
    ("${{ github.token }}", "${{ secrets.TOKEN }}", "gatilho ou segredo"),
    ("${{ github.token }}", "${{ secrets['TOKEN'] }}", "gatilho ou segredo"),
    ("@368f82528645a54fb793d4d04e342629a3f51346 # v5", "@v5", "ação sem hash conhecido"),
    ("@368f82528645a54fb793d4d04e342629a3f51346 # v5", "@368f82528645a54fb793d4d04e342629a3f51347 # v5", "ação sem hash conhecido"),
    ("actions/deploy-pages@", "outro/deploy-pages@", "ação sem hash conhecido"),
    ("uses: actions/deploy-pages@368f82528645a54fb793d4d04e342629a3f51346 # v5",
     "uses: actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9 # v6\n        with:\n          path: dados", "ação sem hash conhecido"),
    ("uses: actions/deploy-pages@368f82528645a54fb793d4d04e342629a3f51346 # v5", "uses: ./.github/workflows/outro.yml", "ação sem hash conhecido"),
    ("run: python -m pytest -q", "run: echo ${{ inputs.classes }}", "interpolação em comando"),
    ("run: python -m pytest -q", "run: |\n          python -m pytest -q\n\n          echo ${{ inputs.classes }}", "interpolação em comando"),
    ("run: python -m pytest -q", "run: |\n          # ${{ inputs.classes }}\n          python -m pytest -q", "interpolação em comando"),
    ('gh release create "$TAG_RELEASE"', 'gh release create "${{ inputs.tag_release }}"', "interpolação em comando"),
    ("persist-credentials: false", "persist-credentials: true", "credencial no checkout"),
    ("        with:\n          persist-credentials: false\n", "", "credencial no checkout"),
    ("run: python -m observatorio.coletar verificar-release build/release",
     "run: python -m observatorio.coletar verificar-release build/release || true", "falha ignorada"),
    ("run: python -m pytest -q", "continue-on-error: true\n        run: python -m pytest -q", "falha ignorada"),
    ("if: inputs.publicar_release", "if: always() && inputs.publicar_release", "falha ignorada"),
    ("path: build/release", "path: dados/coleta_workflow", "caminho fora de build"),
    ("path: build/release", "path: |\n            build/release\n            dados", "caminho fora de build"),
    ("path: build/site", "path: .", "caminho fora de build"),
    ("        with:\n          path: build/site", '        with: {"path": dados}', "caminho fora de build"),
    ("run: python -m pytest -q", '"run": echo ${{ inputs.classes }}', "chave fora do formato"),
    ("\n", "\r\n", "fim de linha"),
])
def test_as_regras_pegam_um_fluxo_estragado(certo, errado, regra):
    texto = _ler_fluxo(PUBLICACAO)
    assert certo in texto
    assert regra in _problemas(texto.replace(certo, errado, 1))


# ---------- fluxo de testes ----------

def test_fluxo_de_testes_so_le_e_nao_usa_nada_do_evento():
    texto = FLUXO.read_text(encoding="utf-8")
    assert re.findall(r"^ *permissions:.*(?:\n +.*)*", texto, re.MULTILINE) == ["permissions:\n  contents: read"]
    assert not re.search(r"pull_request_target|workflow_run|issue_comment|secrets\.|write-all|: *write\b", texto)
    assert "${{" not in texto  # nada do evento entra num comando


def test_acoes_fixadas_pelo_hash_do_commit():
    usos = re.findall(r"uses: *(.*)", FLUXO.read_text(encoding="utf-8"))
    assert usos == ["actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7",
                    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7"]
    assert all(re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40} # v\d+", uso) for uso in usos)


def test_fluxo_roda_os_testes_e_a_auditoria_nos_gatilhos_certos():
    texto = FLUXO.read_text(encoding="utf-8")
    assert re.search(r"^on:\n  push:\n    branches: \[main\]\n  pull_request:\n    branches: \[main\]\n\n", texto, re.MULTILINE)
    for trecho in ("timeout-minutes: 15", 'python-version: "3.14"', "cache: pip", "cache-dependency-path: requirements.txt",
                   "persist-credentials: false", "pip install -r requirements.txt", "python -m pytest -q",
                   "pip install pip-audit==2.10.1", "pip-audit -r requirements.txt"):
        assert trecho in texto
    assert b"\r" not in FLUXO.read_bytes()


# ---------- fluxo de publicação ----------

def _jobs(texto: str) -> dict[str, str]:
    partes = re.split(r"^  (\w+):\n", _sem_comentarios(texto).split("\njobs:\n")[1], flags=re.MULTILINE)
    return dict(zip(partes[1::2], partes[2::2]))


def _bloco(trecho: str, chave: str, recuo: int) -> dict[str, str]:
    """As linhas `nome: valor` logo abaixo de uma chave com esse recuo."""
    achado, = re.findall(rf"^ {{{recuo}}}{chave}:\n((?: {{{recuo + 2}}}\S.*\n)+)", trecho, re.MULTILINE)
    return dict(linha.strip().split(": ", 1) for linha in achado.splitlines())


@pytest.fixture(scope="module")
def jobs() -> dict[str, str]:
    return _jobs(_ler_fluxo(PUBLICACAO))


def _passos(job: str) -> list[str]:
    return re.split(r"^      - ", job.split("    steps:\n")[1], flags=re.MULTILINE)[1:]


def test_publicacao_so_por_disparo_manual_e_uma_por_vez():
    texto = _ler_fluxo(PUBLICACAO)
    gatilhos = texto.split("\non:\n")[1].split("\npermissions:\n")[0]
    # workflow_call é a rodada mensal, que também só começa por disparo manual (tests/test_observatorio_mensal.py).
    assert re.findall(r"^  (\S+):$", gatilhos, re.MULTILINE) == ["workflow_dispatch", "workflow_call"]
    assert "  workflow_dispatch:\n    inputs: &entradas\n" in gatilhos and gatilhos.endswith("  workflow_call:\n    inputs: *entradas\n")
    assert "\nconcurrency:\n  group: publicar\n  cancel-in-progress: false\n\n" in texto


def test_entradas_do_disparo_vem_com_as_travas_desligadas():
    texto = _ler_fluxo(PUBLICACAO)
    nomes = re.findall(r"^      (\w+):$", texto.split("\npermissions:\n")[0], re.MULTILINE)
    entradas = {nome: _bloco(texto, nome, 6) for nome in nomes}
    assert {nome: (e["type"], e["required"], e.get("default")) for nome, e in entradas.items()} == {
        "classes": ("string", "true", None), "mes_cnpj": ("string", "false", '""'), "sem_cadastro": ("boolean", "false", "false"),
        "sem_ipca": ("boolean", "false", "false"), "incluir_anp": ("boolean", "false", "false"),
        "teto_requisicoes": ("string", "false", '"200"'), "aceitar_queda": ("boolean", "false", "false"), "publicar_site": ("boolean", "false", "false"),
        "publicar_release": ("boolean", "false", "false"), "tag_release": ("string", "false", '""'),
        "release_anterior": ("string", "false", '""')}


def test_cada_job_tem_so_a_permissao_que_usa(jobs):
    assert {nome: _bloco(job, "permissions", 4) for nome, job in jobs.items()} == {
        "construir": {"contents": "read"}, "publicar_pages": {"pages": "write", "id-token": "write"},
        "publicar_release": {"contents": "write"}}
    texto = _ler_fluxo(PUBLICACAO)
    assert texto.count("permissions:") == 4 and texto.count(": write") == 3
    assert all(re.search(r"^    timeout-minutes: \d+$", job, re.MULTILINE) for job in jobs.values())


def test_construcao_tem_folga_de_tempo_e_a_publicacao_continua_curta(jobs):
    limites = {nome: [int(n) for n in re.findall(r"^    timeout-minutes: (\d+)$", job, re.MULTILINE)] for nome, job in jobs.items()}
    construir, = limites.pop("construir")
    assert 180 <= construir <= 360  # 360 é o teto de um job no GitHub Actions
    assert limites == {"publicar_pages": [15], "publicar_release": [15]}


def test_publicar_depende_da_construcao_e_da_trava(jobs):
    for nome, trava in (("publicar_pages", "inputs.publicar_site"), ("publicar_release", "inputs.publicar_release")):
        assert f"    needs: construir\n    if: {trava}\n" in jobs[nome]
    assert not re.search(r"^    (?:needs|if):", jobs["construir"], re.MULTILINE)


def test_expressoes_so_em_variavel_de_ambiente_e_no_endereco_do_site(jobs):
    linhas = [linha.strip() for linha in _sem_comentarios(_ler_fluxo(PUBLICACAO)).split("\n") if "${{" in linha]
    entradas = ("classes", "mes_cnpj", "sem_cadastro", "sem_ipca", "incluir_anp", "teto_requisicoes", "aceitar_queda", "publicar_site",
                "publicar_release", "tag_release", "release_anterior")
    esperadas = {nome.upper(): f"${{{{ inputs.{nome} }}}}" for nome in entradas} | {
        nome: f"${{{{ vars.{nome} }}}}" for nome in ("CANAL_URL", "CANAL_RETIRADA_URL", "URL_BASE", "RESPONSAVEL",
                                                     "VERIFICACAO_GOOGLE")}
    assert _bloco(jobs["construir"], "env", 4) == esperadas
    assert sorted(linhas) == sorted([*(f"{nome}: {valor}" for nome, valor in esperadas.items()),
                                     "url: ${{ steps.deploy.outputs.page_url }}", *["GH_TOKEN: ${{ github.token }}"] * 2,
                                     "TAG_RELEASE: ${{ inputs.tag_release }}"])


BAIXAR_A_ANTERIOR = 'gh release download "$RELEASE_ANTERIOR" --dir build/release-anterior'


def test_versao_anterior_so_e_baixada_se_pedida_e_e_conferida_antes_da_coleta(jobs):
    """O token é o de leitura do job e só existe no passo que baixa. Sem a tag, os dois passos são pulados."""
    passos = _passos(jobs["construir"])
    validar, baixar, conferir, da_serie, da_anp, coletar_classes = (
        next(i for i, passo in enumerate(passos) if comando in passo)
        for comando in ("publicar validar", "gh release download", "verificar-release build/release-anterior", "publicar ipca",
                        "publicar anp", "publicar coletar"))
    assert [baixar, conferir, da_serie, da_anp, coletar_classes] == [validar + n for n in range(1, 6)]
    for i in (baixar, conferir):
        assert "        if: inputs.release_anterior != ''\n" in passos[i]
    assert _bloco(passos[baixar], "env", 8) == {"GH_TOKEN": "${{ github.token }}"}
    assert _blocos_run("      - " + passos[baixar]) == [BAIXAR_A_ANTERIOR]
    assert [i for i, passo in enumerate(passos) if "GH_TOKEN" in passo or "github.token" in passo] == [baixar]
    assert _bloco(jobs["construir"], "permissions", 4) == {"contents": "read"}
    assert publicar.RELEASE_ANTERIOR == RAIZ / "build" / "release-anterior"
    # Fora dos dois passos condicionais, nada mais no job depende de haver uma versão anterior.
    assert len(re.findall(r"^        if: ", jobs["construir"], re.MULTILINE)) == 4


def test_construcao_testa_e_confere_antes_de_coletar_e_verifica_antes_de_guardar(jobs):
    assert _blocos_run(jobs["construir"]) == [
        "python -m pip install -r requirements.txt", "python -m pytest -q", "python -m observatorio.publicar validar",
        BAIXAR_A_ANTERIOR, "python -m observatorio.coletar verificar-release build/release-anterior",
        *(f"python -m observatorio.publicar {passo}" for passo in publicar.PASSOS),
        "python -m observatorio.coletar verificar-release build/release"]
    passos = _passos(jobs["construir"])
    conferido = next(i for i, passo in enumerate(passos) if passo.rstrip().endswith("verificar-release build/release"))
    guardam = [i for i, passo in enumerate(passos) if "upload" in passo]
    assert guardam == [conferido + 1, conferido + 2] == [len(passos) - 2, len(passos) - 1]


def test_so_o_que_ja_foi_mascarado_vira_artefato(jobs):
    do_site, dos_anexos = _passos(jobs["construir"])[-2:]
    assert "        if: inputs.publicar_site\n        uses: actions/upload-pages-artifact@" in do_site
    assert _bloco(do_site, "with", 8) == {"path": "build/site"}
    assert "        if: inputs.publicar_release\n        uses: actions/upload-artifact@" in dos_anexos
    assert _bloco(dos_anexos, "with", 8) == {"name": "release", "path": "build/release", "if-no-files-found": "error",
                                             "retention-days": "1"}
    assert (publicar.SITE, publicar.RELEASE) == (RAIZ / "build" / "site", RAIZ / "build" / "release")
    # A pasta da coleta nem é citada, e não há cache nenhum, nem o do pip.
    assert not re.search(r"\bdados/|\bcache\b", _sem_comentarios(_ler_fluxo(PUBLICACAO)))


def test_pages_so_publica_o_artefato(jobs):
    job = jobs["publicar_pages"]
    assert _bloco(job, "environment", 4) == {"name": "github-pages", "url": "${{ steps.deploy.outputs.page_url }}"}
    assert re.findall(r"uses: (\S+)@", job) == ["actions/deploy-pages"] and "        id: deploy\n" in job
    assert _blocos_run(job) == []


def test_release_baixa_so_os_anexos_e_verifica_de_novo_antes_de_criar(jobs):
    passos = _passos(jobs["publicar_release"])
    baixar, verificar, criar = passos[-3:]
    assert "uses: actions/download-artifact@" in baixar and _bloco(baixar, "with", 8) == {"name": "release", "path": "build/release"}
    assert _blocos_run("      - " + verificar) == ["python -m observatorio.coletar verificar-release build/release"]
    assert _bloco(criar, "env", 8) == {"GH_TOKEN": "${{ github.token }}", "TAG_RELEASE": "${{ inputs.tag_release }}"}
    comando, = _blocos_run("      - " + criar)
    conferencia, criacao = comando.split("\nfi\n")  # antes da criação só vem a conferência da tag
    assert conferencia.startswith('if resposta=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/tags/$TAG_RELEASE" 2>&1); then\n')
    assert "release create" not in conferencia
    assert criacao.startswith('gh release create "$TAG_RELEASE" build/release/* \\\n--target "$GITHUB_SHA" \\\n')
    assert jobs["publicar_release"].count("github.token") == jobs["publicar_release"].count("GH_TOKEN") == 1
    texto = _sem_comentarios(_ler_fluxo(PUBLICACAO))
    assert re.findall(r"\bgh +(\w+ \w+)", texto) == ["release download", "release create"]
    assert texto.count("github.token") == texto.count("GH_TOKEN") == 2


def _rodar_no_bash(script: str) -> subprocess.CompletedProcess:
    return subprocess.run([shutil.which("bash"), "-e"], input=script.encode("utf-8"), capture_output=True, timeout=60)


@pytest.fixture(scope="module")
def com_bash():
    """No Windows, o `bash` achado pode ser o do WSL sem nenhuma distribuição instalada."""
    if shutil.which("bash") is None or _rodar_no_bash("echo certo\n").stdout.strip() != b"certo":
        pytest.skip("sem um bash que rode")


@pytest.mark.parametrize("resposta, saida_do_gh, cria, aviso", [
    ('{"message":"Not Found","status":"404"}gh: Not Found (HTTP 404)', 1, True, ""),
    ('{"ref":"refs/tags/dados-1","object":{"type":"commit"}}', 0, False, "já existe no repositório"),
    ("gh: Server Error (HTTP 500)", 1, False, "Não deu para conferir"), ("error connecting to api.github.com", 1, False, "Não deu para conferir"),
    ("", 4, False, "Não deu para conferir")])
def test_release_so_e_criada_se_a_tag_ainda_nao_existe(jobs, com_bash, resposta, saida_do_gh, cria, aviso):
    """O comando do fluxo, com um `gh` falso: com a tag no repositório, o de verdade ignoraria o --target."""
    comando, = _blocos_run("      - " + _passos(jobs["publicar_release"])[-1])
    falso = f"""TAG_RELEASE=dados-1 GITHUB_REPOSITORY=exemplo/dados GITHUB_SHA=abc
gh() {{
  if [ "$1" = api ]; then
    [ "$2" = repos/exemplo/dados/git/ref/tags/dados-1 ] || exit 9
    echo '{resposta}' >&2
    return {saida_do_gh}
  fi
  echo "CHAMOU $1 $2 $3"
}}
"""
    feito = _rodar_no_bash(falso + comando + "\n")
    assert (feito.returncode == 0) == cria and (b"CHAMOU release create dados-1" in feito.stdout) == cria
    assert aviso in feito.stderr.decode("utf-8")


def test_anexo_de_cada_versao_tem_o_que_o_comando_da_release_envia(anexos):
    # O `*` do comando não alcança arquivo oculto nem subpasta, e o gh lê `#` no nome como rótulo.
    assert all(caminho.is_file() and re.fullmatch(r"[a-z0-9][a-z0-9.-]*", caminho.name) for caminho in anexos.iterdir())
