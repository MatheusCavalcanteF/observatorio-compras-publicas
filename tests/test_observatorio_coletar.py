"""Coleta retomável, anexos de versão e fluxo de testes. A fonte é falsa e qualquer conexão é recusada."""
import hashlib
import json
import re
import shutil
import socket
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
from observatorio import coletar, exportar, fornecedores, gerar, precos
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


# ---------- geração a partir da coleta ----------

def test_geracao_completa_a_partir_da_coleta(pronta, tmp_path):
    carga = coletar.carregar_carga(pronta)
    medidas = gerar.gerar(carga, ficticio.cadastro(), tmp_path / "site")
    assert (medidas["registros"], medidas["pdms_conciliados"], medidas["conciliacao"]["fechou"]) == (61, 2, True)
    assert medidas["coleta_fim"] == carga.coleta_fim
    pagina = (tmp_path / "site" / "material" / "500.html").read_text(encoding="utf-8")
    assert "Carga parcial" not in pagina and "DISTRIBUIDORA MODELO LTDA" in pagina


def test_consultas_que_se_cruzam_contam_cada_registro_uma_vez(tmp_path):
    rodar(tmp_path / "c", Fonte(), pdms=[500], codigos=[100])
    medidas = gerar.gerar(coletar.carregar_carga(tmp_path / "c"), ficticio.cadastro(), tmp_path / "site")
    assert (medidas["registros"], medidas["conciliacao"]["linhas_lidas"], medidas["conciliacao"]["repetidas"]) == (58, 116, 58)


def _textos(pasta: Path) -> str:
    return "\n".join(str(pq.ParquetFile(a).read().to_pylist()) if a.suffix == ".parquet" else a.read_text(encoding="utf-8")
                     for a in pasta.rglob("*") if a.is_file())


def test_gerar_com_coleta_e_sem_cadastro_mascara_todos(pronta, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda registros: pytest.fail("não era para ler o cadastro"))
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


def test_gerar_sem_opcao_nova_continua_no_cache_com_cadastro(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(gerar, "carga_do_cache", ficticio.carga)
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda registros: ficticio.cadastro())
    assert gerar.main(["--saida", str(tmp_path / "site")]) == 0
    medidas = json.loads(capsys.readouterr().out)
    assert medidas["registros_por_classe_de_fornecedor"][p.PESSOA_JURIDICA] > 0 and medidas["cadastro_do_cnpj"] == "2026-11"


# ---------- anexos de versão ----------

@pytest.fixture(scope="module")
def modelo(tmp_path_factory) -> tuple[Path, fornecedores.Guarda]:
    pasta = tmp_path_factory.mktemp("modelo") / "site"
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), pasta)
    return pasta, exportar.tratar(ficticio.carga(), ficticio.cadastro()).fornecedores.guarda


@pytest.fixture
def publicado(modelo, tmp_path) -> Path:
    return Path(shutil.copytree(modelo[0], tmp_path / "site"))


@pytest.fixture
def guarda(modelo):
    return modelo[1]


@pytest.fixture
def anexos(publicado, guarda, tmp_path) -> Path:
    coletar.preparar_release(publicado, tmp_path / "anexos", guarda)
    return tmp_path / "anexos"


PARQUETS = {"classe-7510-2026.parquet", "classe-7510-sem-data.parquet", "classe-8110-2025.parquet"}


def ler(caminho: Path) -> dict:
    return json.loads(caminho.read_text(encoding="utf-8"))


def gravar(caminho: Path, conteudo) -> None:
    caminho.write_text(json.dumps(conteudo, ensure_ascii=False), encoding="utf-8")


def sha(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def test_release_leva_so_o_que_ja_esta_mascarado(publicado, guarda, tmp_path):
    (publicado / "bruto.jsonl").write_text(ficticio.CPF, encoding="utf-8")
    indice = coletar.preparar_release(publicado, tmp_path / "anexos", guarda)
    pasta = tmp_path / "anexos"
    # Anexo de versão não tem pasta: a classe e o ano vão no nome.
    assert {arquivo.name for arquivo in pasta.iterdir()} == PARQUETS | {"manifesto.json", "conciliacao.json", "release-manifesto.json"}
    assert indice == ler(pasta / "release-manifesto.json")
    assert {a["arquivo"]: a["origem"] for a in indice["arquivos"]}["classe-7510-2026.parquet"] == "dados/parquet/classe-7510/2026.parquet"
    for arquivo in indice["arquivos"]:
        assert (pasta / arquivo["arquivo"]).read_bytes() == (publicado / arquivo["origem"]).read_bytes()
        assert (arquivo["bytes"], arquivo["sha256"]) == ((pasta / arquivo["arquivo"]).stat().st_size, sha(pasta / arquivo["arquivo"]))
    assert (indice["registros"], indice["coleta_fim"], indice["cadastro_do_cnpj"]) == (61, "2026-11-13T04:14:12Z", "2026-11")
    assert coletar.verificar_release(pasta) == indice


def test_release_recusa_conciliacao_aberta(publicado, guarda, tmp_path):
    caminho, manifesto = publicado / "dados" / "conciliacao.json", ler(publicado / "dados" / "manifesto.json")
    for mudanca in ({"fechou": False}, {"por_pdm": [{**linha, "fechou": False} for linha in ler(caminho)["por_pdm"]]}):
        gravar(caminho, {**ler(caminho), **mudanca})
        for arquivo in manifesto["arquivos"]:  # manifesto refeito: quem recusa é a conciliação, não o SHA-256
            if arquivo["arquivo"] == "dados/conciliacao.json":
                arquivo.update(sha256=sha(caminho), bytes=caminho.stat().st_size)
        gravar(publicado / "dados" / "manifesto.json", manifesto)
        with pytest.raises(exportar.ConciliacaoAberta):
            coletar.preparar_release(publicado, tmp_path / "anexos", guarda)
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
def test_release_recusa_site_que_nao_bate_com_o_manifesto(publicado, guarda, tmp_path, estrago):
    estrago(publicado)
    with pytest.raises(coletar.ReleaseInvalido):
        coletar.preparar_release(publicado, tmp_path / "anexos", guarda)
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


def test_release_recusa_vazamento_mesmo_com_o_manifesto_certo(publicado, guarda, tmp_path):
    _trocar_valor(publicado / "dados/parquet/classe-7510/2026.parquet", 1, marca=ficticio.NOMES_SECRETOS["mei"])
    _refazer_manifesto(publicado)
    with pytest.raises(exportar.DadoPessoalNaSaida) as erro:
        coletar.preparar_release(publicado, tmp_path / "anexos", guarda)
    assert "classe-7510-2026.parquet" in str(erro.value) and "OCULTO" not in str(erro.value)
    assert [caminho.name for caminho in tmp_path.iterdir()] == ["site"]


def test_release_nao_escreve_por_cima(publicado, guarda, tmp_path):
    (tmp_path / "anexos").mkdir()
    (tmp_path / "anexos" / "meu.txt").write_text("importante", encoding="utf-8")
    with pytest.raises(coletar.ReleaseInvalido, match="vazia"):
        coletar.preparar_release(publicado, tmp_path / "anexos", guarda)
    assert (tmp_path / "anexos" / "meu.txt").read_text(encoding="utf-8") == "importante"


@pytest.mark.parametrize("limite,valor", [("ANEXOS_POR_VERSAO", 5), ("BYTES_POR_ANEXO", 1000)])
def test_release_respeita_os_limites_de_anexo(publicado, guarda, tmp_path, monkeypatch, limite, valor):
    assert (coletar.ANEXOS_POR_VERSAO, coletar.BYTES_POR_ANEXO) == (1000, 2 * 1024**3)
    monkeypatch.setattr(coletar, limite, valor)
    with pytest.raises(coletar.ReleaseInvalido, match="limite"):
        coletar.preparar_release(publicado, tmp_path / "anexos", guarda)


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


# ---------- fluxo de testes no repositório ----------

FLUXO = RAIZ / ".github" / "workflows" / "ci.yml"


def test_fluxos_tem_permissao_minima_e_nao_rodam_codigo_de_fora_com_segredo():
    fluxos = sorted(FLUXO.parent.iterdir())
    assert FLUXO in fluxos
    for fluxo in fluxos:
        texto = fluxo.read_text(encoding="utf-8")
        assert re.findall(r"^ *permissions:.*(?:\n +.*)*", texto, re.MULTILINE) == ["permissions:\n  contents: read"], fluxo.name
        assert not re.search(r"pull_request_target|workflow_run|issue_comment|secrets\.|write-all|: *write\b", texto), fluxo.name
        assert "${{" not in texto, fluxo.name  # nada do evento entra num comando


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
