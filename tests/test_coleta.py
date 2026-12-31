"""Testes do cliente de coleta. Nenhum deles usa rede: o transporte é falso."""
import http.client
import json
from pathlib import Path

import pytest

from investigacao import coleta

CATALOGO = {
    "intervalo": 1.0,
    "bloqueios": 3,
    "fontes": {"fonte.exemplo.gov.br": {"nome": "Fonte de teste", "teto": 5},
               "outra.exemplo.gov.br": {"nome": "Outra fonte de teste", "teto": 2}},
}
URL = "https://fonte.exemplo.gov.br/itens"


class Falso:
    """Transporte, relógio e espera falsos, com as chamadas anotadas."""

    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.chamadas = []
        self.pedidos = []
        self.esperas = []
        self.agora = 100.0

    def transporte(self, url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        self.chamadas.append((url, cabecalhos))
        self.pedidos.append((metodo, corpo))
        self.agora += 0.25
        status, corpo = self.respostas.pop(0) if self.respostas else (200, b"{}")
        cabecalhos_resposta = {}
        if isinstance(corpo, dict):
            cabecalhos_resposta, corpo = corpo, b""
        return status, cabecalhos_resposta, corpo

    def dormir(self, segundos):
        self.esperas.append(segundos)
        self.agora += segundos

    def relogio(self):
        return self.agora


def novo(tmp_path, respostas=()):
    falso = Falso(respostas)
    coletor = coleta.Coletor(catalogo=CATALOGO, pasta_cache=tmp_path, transporte=falso.transporte,
                             dormir=falso.dormir, relogio=falso.relogio)
    return coletor, falso


def test_segunda_leitura_vem_do_cache_e_nao_conta(tmp_path):
    coletor, falso = novo(tmp_path, [(200, b'{"a": 1}')])
    primeira = coletor.obter(URL, {"pagina": 1})
    segunda = coletor.obter(URL, {"pagina": 1})
    assert primeira.json() == segunda.json() == {"a": 1}
    assert (primeira.do_cache, segunda.do_cache) == (False, True)
    assert len(falso.chamadas) == 1
    assert coletor.orcamento()["fonte.exemplo.gov.br"]["requisicoes"] == 1


def test_parametros_em_qualquer_ordem_tem_a_mesma_chave(tmp_path):
    coletor, falso = novo(tmp_path)
    coletor.obter(URL, {"b": 2, "a": 1})
    coletor.obter(URL, {"a": 1, "b": 2})
    assert len(falso.chamadas) == 1
    assert falso.chamadas[0][0] == URL + "?a=1&b=2"


def test_user_agent_do_projeto_sem_endereco_de_email(tmp_path):
    coletor, falso = novo(tmp_path)
    coletor.obter(URL)
    agente = falso.chamadas[0][1]["User-Agent"]
    assert agente.startswith("observatorio-compras-publicas/")
    assert "@" not in agente and "Mozilla" not in agente


def test_teto_interrompe_antes_da_chamada_seguinte(tmp_path):
    coletor, falso = novo(tmp_path)
    for pagina in range(5):
        coletor.obter(URL, {"pagina": pagina})
    with pytest.raises(coleta.TetoAtingido):
        coletor.obter(URL, {"pagina": 99})
    assert len(falso.chamadas) == 5


def test_teto_e_separado_por_fonte(tmp_path):
    coletor, falso = novo(tmp_path)
    for pagina in range(5):
        coletor.obter(URL, {"pagina": pagina})
    coletor.obter("https://outra.exemplo.gov.br/x")
    assert coletor.orcamento()["outra.exemplo.gov.br"]["requisicoes"] == 1


def test_falha_ao_gravar_a_conta_preserva_a_anterior_e_nao_deixa_sobra(tmp_path, monkeypatch):
    coletor, falso = novo(tmp_path)
    coletor.obter(URL, {"pagina": 1})
    conta = tmp_path / "_orcamento" / "fonte.exemplo.gov.br.json"
    antes = conta.read_bytes()

    def falhar(*_):
        raise PermissionError("arquivo em uso")
    monkeypatch.setattr(Path, "replace", falhar)
    with pytest.raises(PermissionError, match="em uso"):
        coletor.obter(URL, {"pagina": 2})
    assert [item.name for item in conta.parent.iterdir()] == [conta.name] and conta.read_bytes() == antes
    assert len(falso.chamadas) == 1  # sem a conta gravada, o pedido não sai


def test_intervalo_minimo_entre_chamadas(tmp_path):
    coletor, falso = novo(tmp_path)
    coletor.obter(URL, {"pagina": 1})
    coletor.obter(URL, {"pagina": 2})
    assert falso.esperas == [1.0]


def test_terceiro_bloqueio_seguido_para_a_fonte(tmp_path):
    coletor, falso = novo(tmp_path, [(429, b""), (403, b""), (429, b"")])
    with pytest.raises(coleta.FonteBloqueada):
        coletor.obter(URL)
    assert len(falso.chamadas) == 3
    # A parada fica gravada: uma nova execução não volta a chamar a fonte.
    outro, falso2 = novo(tmp_path)
    with pytest.raises(coleta.FonteBloqueada):
        outro.obter(URL, {"pagina": 2})
    assert falso2.chamadas == []


def test_bloqueio_isolado_nao_para_e_o_contador_zera(tmp_path):
    coletor, falso = novo(tmp_path, [(429, b""), (429, b""), (200, b"{}"), (429, b""), (200, b"[]")])
    assert coletor.obter(URL).status == 200
    assert coletor.obter(URL, {"pagina": 2}).status == 200
    conta = coletor.orcamento()["fonte.exemplo.gov.br"]
    assert conta["requisicoes"] == 5 and conta["bloqueios_seguidos"] == 0 and not conta["parada"]


def test_erro_do_servidor_tem_novas_tentativas_e_todas_contam(tmp_path):
    coletor, falso = novo(tmp_path, [(500, b""), (0, b"falha"), (200, b"{}")])
    assert coletor.obter(URL).status == 200
    assert coletor.orcamento()["fonte.exemplo.gov.br"]["requisicoes"] == 3


def test_erro_do_servidor_nao_fica_no_cache(tmp_path):
    coletor, falso = novo(tmp_path, [(500, b""), (500, b""), (500, b"")])
    assert coletor.obter(URL).status == 500
    assert coletor.no_cache(URL) is None


@pytest.mark.parametrize("url", [
    "https://exemplo.com/x",
    "http://fonte.exemplo.gov.br/x",
    "https://fonte.exemplo.gov.br.exemplo.com/x",
    "https://usuario:senha@fonte.exemplo.gov.br/x",
])
def test_dominio_fora_do_catalogo_e_recusado_sem_rede(tmp_path, url):
    coletor, falso = novo(tmp_path)
    with pytest.raises(coleta.DominioForaDoCatalogo):
        coletor.obter(url)
    assert falso.chamadas == []


def test_redirecionamento_para_fora_do_catalogo_e_recusado(tmp_path):
    coletor, falso = novo(tmp_path, [(302, {"Location": "https://exemplo.com/destino"})])
    with pytest.raises(coleta.DominioForaDoCatalogo):
        coletor.obter(URL)
    assert len(falso.chamadas) == 1


DO_SERVIDOR_COMPARTILHADO = "https://arquivos.exemplo.com/fonte/dados/"


def com_caminho(tmp_path, respostas=()):
    coletor, falso = novo(tmp_path, respostas)
    fontes = {**CATALOGO["fontes"], "arquivos.exemplo.com": {"nome": "Servidor compartilhado", "teto": 5, "caminho": "/fonte/dados/"}}
    coletor.catalogo = {**CATALOGO, "fontes": fontes}
    return coletor, falso


@pytest.mark.parametrize("url", [
    "https://arquivos.exemplo.com/", "https://arquivos.exemplo.com/outro/dados/a.zip", "https://arquivos.exemplo.com/fonte/dados",
    "https://arquivos.exemplo.com/fonte/dados-de-outro/a.zip", DO_SERVIDOR_COMPARTILHADO + "../../outro/a.zip",
    DO_SERVIDOR_COMPARTILHADO + "%2e%2e/%2e%2e/outro/a.zip", DO_SERVIDOR_COMPARTILHADO + "%252e%252e/outro/a.zip",
    DO_SERVIDOR_COMPARTILHADO + "..%5coutro/a.zip"])
def test_em_servidor_compartilhado_so_vale_a_pasta_da_fonte(tmp_path, url):
    coletor, falso = com_caminho(tmp_path)
    with pytest.raises(coleta.DominioForaDoCatalogo, match="fora da pasta"):
        coletor.obter(url)
    with pytest.raises(coleta.DominioForaDoCatalogo), coletor.fluxo(url):
        pass
    assert falso.chamadas == []


def test_pasta_da_fonte_e_aceita_e_redirecionamento_para_fora_dela_nao(tmp_path):
    coletor, falso = com_caminho(tmp_path, [(200, b"ok"), (302, {"Location": "/outro/b.zip"})])
    assert coletor.obter(DO_SERVIDOR_COMPARTILHADO + "a.zip").corpo == b"ok"
    with pytest.raises(coleta.DominioForaDoCatalogo, match="fora da pasta"):
        coletor.obter(DO_SERVIDOR_COMPARTILHADO + "b.zip")
    assert len(falso.chamadas) == 2


def test_redirecionamento_dentro_do_catalogo_e_seguido_e_contado(tmp_path):
    coletor, falso = novo(tmp_path, [(301, {"Location": "/novo"}), (200, b"ok")])
    assert coletor.obter(URL).corpo == b"ok"
    assert coletor.orcamento()["fonte.exemplo.gov.br"]["requisicoes"] == 2
    assert coletor.obter(URL).do_cache and len(falso.chamadas) == 2


def test_redirecionamento_em_circulo_devolve_a_resposta_sem_repetir(tmp_path):
    coletor, falso = novo(tmp_path, [(302, {"Location": URL})])
    assert coletor.obter(URL).status == 302
    assert len(falso.chamadas) == 1
    assert coletor.no_cache(URL) is None


def test_catalogo_versionado_tem_os_tetos_combinados():
    catalogo = coleta.carregar_catalogo()
    assert catalogo["intervalo"] == 1.0 and catalogo["bloqueios"] == 3
    assert catalogo["fontes"]["dadosabertos.compras.gov.br"]["teto"] == 1500
    assert catalogo["fontes"]["pncp.gov.br"]["teto"] == 800
    # 22 arquivos por mês no cruzamento do CNPJ, mais a listagem e alguma nova tentativa.
    assert catalogo["fontes"]["arquivos.receitafederal.gov.br"]["teto"] == 60
    # Dois arquivos por dia, um de cada cadastro de sanções.
    assert catalogo["fontes"]["dadosabertos-download.cgu.gov.br"]["teto"] == 10
    da_medicao_23 = {"tcers.tc.br": 5, "sites.tcu.gov.br": 10, "certidoes.apps.tcu.gov.br": 5, "dados-abertos.apps.tcu.gov.br": 5,
                     "api.queridodiario.org.br": 10, "docs.queridodiario.ok.org.br": 5}
    assert {dominio: catalogo["fontes"][dominio]["teto"] for dominio in da_medicao_23} == da_medicao_23
    da_medicao_24 = {"dadosabertos.saude.gov.br": 5, "s3.sa-east-1.amazonaws.com": 15}
    assert {dominio: catalogo["fontes"][dominio]["teto"] for dominio in da_medicao_24} == da_medicao_24
    # O servidor é de muitos donos: só a pasta do BPS, e nenhuma outra fonte precisa disso.
    assert {dominio: fonte["caminho"] for dominio, fonte in catalogo["fontes"].items() if "caminho" in fonte} == {
        "s3.sa-east-1.amazonaws.com": "/ckan.saude.gov.br/BPS/"}
    # Só sondagem, sem coleta.
    assert catalogo["fontes"]["veiculos.fipe.org.br"]["teto"] == 5
    demais = {d: f["teto"] for d, f in catalogo["fontes"].items()
              if d not in ("dadosabertos.compras.gov.br", "pncp.gov.br", "arquivos.receitafederal.gov.br",
                           "dadosabertos-download.cgu.gov.br", "veiculos.fipe.org.br", *da_medicao_23, *da_medicao_24)}
    assert demais and set(demais.values()) == {30}


def test_registro_de_chamadas_e_gravado(tmp_path):
    coletor, falso = novo(tmp_path)
    coletor.obter(URL)
    linhas = (tmp_path / "_registro.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(linhas[0])["status"] == 200


LISTAGEM = b'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:"></d:multistatus>'
CORPO_PROPFIND = b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'


def test_propfind_envia_metodo_corpo_e_profundidade_e_guarda_a_listagem(tmp_path):
    coletor, falso = novo(tmp_path, [(207, LISTAGEM)])
    resposta = coletor.obter(URL, metodo="PROPFIND", cabecalhos={"Depth": "1"}, corpo=CORPO_PROPFIND)
    assert resposta.status == 207 and resposta.corpo == LISTAGEM
    assert falso.pedidos == [("PROPFIND", CORPO_PROPFIND)]
    assert falso.chamadas[0][1]["Depth"] == "1"
    repetida = coletor.obter(URL, metodo="PROPFIND", cabecalhos={"depth": "1"}, corpo=CORPO_PROPFIND)
    assert repetida.do_cache and len(falso.chamadas) == 1


def test_propfind_e_get_da_mesma_url_tem_caches_separados(tmp_path):
    coletor, falso = novo(tmp_path, [(207, LISTAGEM), (200, b"pagina")])
    coletor.obter(URL, metodo="PROPFIND", cabecalhos={"Depth": "1"}, corpo=CORPO_PROPFIND)
    assert coletor.obter(URL).corpo == b"pagina"
    assert [m for m, _ in falso.pedidos] == ["PROPFIND", "GET"]
    assert coletor.orcamento()["fonte.exemplo.gov.br"]["requisicoes"] == 2


def test_profundidade_diferente_nao_reaproveita_o_cache(tmp_path):
    coletor, falso = novo(tmp_path, [(207, LISTAGEM), (207, LISTAGEM)])
    coletor.obter(URL, metodo="PROPFIND", cabecalhos={"Depth": "0"}, corpo=CORPO_PROPFIND)
    coletor.obter(URL, metodo="PROPFIND", cabecalhos={"Depth": "1"}, corpo=CORPO_PROPFIND)
    assert len(falso.chamadas) == 2


def test_get_simples_mantem_a_chave_de_cache_antiga(tmp_path):
    import hashlib
    coletor, _ = novo(tmp_path, [(200, b"ok")])
    coletor.obter(URL)
    chave = hashlib.sha256(URL.encode("utf-8")).hexdigest()
    assert (tmp_path / "fonte.exemplo.gov.br" / f"{chave}.corpo").read_bytes() == b"ok"


@pytest.mark.parametrize("metodo", ["POST", "PUT", "DELETE", "MKCOL", "MOVE", "PATCH"])
def test_metodo_de_escrita_e_recusado_sem_rede(tmp_path, metodo):
    coletor, falso = novo(tmp_path)
    with pytest.raises(coleta.ErroDeColeta):
        coletor.obter(URL, metodo=metodo, corpo=b"x")
    assert falso.chamadas == []


@pytest.mark.parametrize("cabecalho", ["User-Agent", "Authorization", "Cookie", "Destination"])
def test_cabecalho_fora_da_lista_e_recusado_sem_rede(tmp_path, cabecalho):
    coletor, falso = novo(tmp_path)
    with pytest.raises(coleta.ErroDeColeta):
        coletor.obter(URL, metodo="PROPFIND", cabecalhos={cabecalho: "x"})
    assert falso.chamadas == []


def test_registro_anota_o_metodo(tmp_path):
    coletor, _ = novo(tmp_path, [(207, LISTAGEM)])
    coletor.obter(URL, metodo="PROPFIND", cabecalhos={"Depth": "1"})
    linha = json.loads((tmp_path / "_registro.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert (linha["metodo"], linha["status"]) == ("PROPFIND", 207)


# --- GET em fluxo, para arquivos grandes ---

class FalsoFluxo:
    """Transporte em fluxo falso. Cada resposta é (status, cabeçalhos, blocos); um bloco que é
    exceção é levantado quando a leitura chega nele, como uma conexão que cai no meio."""

    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.chamadas = []
        self.fechadas = 0
        self.lidos = 0
        self.agora = 100.0
        self.esperas = []

    def transporte(self, url, cabecalhos, tempo_limite):
        self.chamadas.append((url, cabecalhos))
        self.agora += 0.25
        status, cabecalhos_resposta, blocos = self.respostas.pop(0) if self.respostas else (200, {}, [b"ok"])

        def gerar():
            for bloco in blocos:
                if isinstance(bloco, BaseException):
                    raise bloco
                self.lidos += 1
                self.agora += 1.0
                yield bloco

        def fechar():
            self.fechadas += 1

        return status, cabecalhos_resposta, gerar(), fechar

    def dormir(self, segundos):
        self.esperas.append(segundos)
        self.agora += segundos

    def relogio(self):
        return self.agora


def novo_fluxo(tmp_path, respostas=()):
    falso = FalsoFluxo(respostas)
    coletor = coleta.Coletor(catalogo=CATALOGO, pasta_cache=tmp_path, transporte=None, dormir=falso.dormir,
                             relogio=falso.relogio, transporte_em_fluxo=falso.transporte)
    return coletor, falso


def _registro(tmp_path):
    return [json.loads(linha) for linha in (tmp_path / "_registro.jsonl").read_text(encoding="utf-8").splitlines()]


def test_fluxo_entrega_os_blocos_sem_cache_e_registra_os_bytes(tmp_path):
    cabecalhos = {"Content-Length": "6", "ETag": '"abc"', "Set-Cookie": "x"}
    coletor, falso = novo_fluxo(tmp_path, [(200, cabecalhos, [b"abc", b"def"])])
    with coletor.fluxo(URL) as resposta:
        assert resposta.status == 200 and b"".join(resposta.blocos) == b"abcdef"
        assert resposta.bytes_lidos == 6
        assert resposta.cabecalho("etag") == '"abc"' and resposta.cabecalho("set-cookie") is None
    assert falso.fechadas == 1
    # Nada no cache: só a conta do teto e o registro de chamadas.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["_orcamento", "_registro.jsonl"]
    assert coletor.no_cache(URL) is None
    linha, = _registro(tmp_path)
    assert (linha["metodo"], linha["status"], linha["bytes"], linha["em_fluxo"]) == ("GET", 200, 6, True)
    assert coletor.orcamento()["fonte.exemplo.gov.br"]["requisicoes"] == 1


def test_fluxo_le_um_bloco_de_cada_vez(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(200, {}, [b"a", b"b", b"c"])])
    with coletor.fluxo(URL) as resposta:
        assert falso.lidos == 0
        assert next(resposta.blocos) == b"a" and falso.lidos == 1


def test_fluxo_usa_o_user_agent_do_projeto_e_so_get(tmp_path):
    coletor, falso = novo_fluxo(tmp_path)
    with coletor.fluxo(URL) as resposta:
        list(resposta.blocos)
    url, cabecalhos = falso.chamadas[0]
    assert url == URL and set(cabecalhos) == {"Accept", "User-Agent"}
    assert cabecalhos["User-Agent"] == coleta.USER_AGENT and "@" not in cabecalhos["User-Agent"]
    with pytest.raises(TypeError):
        coletor.fluxo(URL, metodo="POST")


@pytest.mark.parametrize("url", [
    "https://exemplo.com/x",
    "http://fonte.exemplo.gov.br/x",
    "https://usuario:senha@fonte.exemplo.gov.br/x",
])
def test_fluxo_recusa_dominio_fora_do_catalogo_sem_rede(tmp_path, url):
    coletor, falso = novo_fluxo(tmp_path)
    with pytest.raises(coleta.DominioForaDoCatalogo):
        with coletor.fluxo(url):
            pass
    assert falso.chamadas == []


def test_fluxo_recusa_redirecionamento_para_fora_do_catalogo(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(302, {"Location": "https://exemplo.com/arquivo.zip"}, [])])
    with pytest.raises(coleta.DominioForaDoCatalogo):
        with coletor.fluxo(URL):
            pass
    assert len(falso.chamadas) == 1 and falso.fechadas == 1


def test_fluxo_segue_redirecionamento_no_catalogo_e_conta_as_duas_chamadas(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(302, {"Location": "/novo.zip"}, []), (200, {}, [b"zip"])])
    with coletor.fluxo(URL) as resposta:
        assert resposta.url == "https://fonte.exemplo.gov.br/novo.zip" and b"".join(resposta.blocos) == b"zip"
    assert coletor.orcamento()["fonte.exemplo.gov.br"]["requisicoes"] == 2
    assert [linha["status"] for linha in _registro(tmp_path)] == [302, 200]


def test_fluxo_recusa_redirecionamento_em_circulo(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(302, {"Location": URL}, [])])
    with pytest.raises(coleta.ErroDeColeta, match="círculo"):
        with coletor.fluxo(URL):
            pass


def test_fluxo_tenta_de_novo_antes_do_corpo_e_todas_contam(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(503, {}, []), (0, {}, []), (200, {}, [b"ok"])])
    with coletor.fluxo(URL) as resposta:
        assert b"".join(resposta.blocos) == b"ok"
    assert coletor.orcamento()["fonte.exemplo.gov.br"]["requisicoes"] == 3
    assert [linha["status"] for linha in _registro(tmp_path)] == [503, 0, 200]
    assert falso.fechadas == 3


def test_queda_no_meio_do_corpo_vira_falha_de_rede_sem_nova_tentativa(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(200, {}, [b"abc", ConnectionResetError("caiu")])])
    with pytest.raises(coleta.FalhaDeRede, match="depois de 3 bytes"):
        with coletor.fluxo(URL) as resposta:
            list(resposta.blocos)
    assert len(falso.chamadas) == 1 and falso.fechadas == 1
    linha, = _registro(tmp_path)
    assert linha["bytes"] == 3


def test_leitura_incompleta_do_http_tambem_vira_falha_de_rede(tmp_path):
    import http.client
    coletor, _ = novo_fluxo(tmp_path, [(200, {}, [b"abc", http.client.IncompleteRead(b"")])])
    with pytest.raises(coleta.FalhaDeRede):
        with coletor.fluxo(URL) as resposta:
            list(resposta.blocos)


def test_fluxo_respeita_o_teto_e_o_bloqueio(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(429, {}, []), (403, {}, []), (429, {}, [])])
    with pytest.raises(coleta.FonteBloqueada):
        with coletor.fluxo(URL):
            pass
    assert len(falso.chamadas) == 3 and falso.fechadas == 3
    coletor, falso = novo_fluxo(tmp_path / "outro")
    for _ in range(5):
        with coletor.fluxo(URL) as resposta:
            list(resposta.blocos)
    with pytest.raises(coleta.TetoAtingido):
        with coletor.fluxo(URL):
            pass
    assert len(falso.chamadas) == 5


def test_intervalo_conta_do_fim_do_download(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(200, {}, [b"a", b"b", b"c"]), (200, {}, [b"d"])])
    with coletor.fluxo(URL) as resposta:
        list(resposta.blocos)  # cada bloco leva 1 segundo no relógio falso
    with coletor.fluxo(URL) as resposta:
        list(resposta.blocos)
    assert falso.esperas == [1.0]


def test_erro_de_status_sai_sem_corpo_e_quem_le_confere(tmp_path):
    coletor, _ = novo_fluxo(tmp_path, [(404, {}, [])])
    with coletor.fluxo(URL) as resposta:
        assert resposta.status == 404 and list(resposta.blocos) == []


def test_fluxo_com_inicio_pede_so_o_que_falta_e_registra_o_trecho(tmp_path):
    trecho = {"Content-Length": "3", "Content-Range": "bytes 4-6/7", "ETag": '"abc"'}
    coletor, falso = novo_fluxo(tmp_path, [(200, {}, [b"ok"]), (206, trecho, [b"efg"])])
    with coletor.fluxo(URL) as resposta:
        list(resposta.blocos)
    with coletor.fluxo(URL, inicio=4) as resposta:
        assert resposta.status == 206 and b"".join(resposta.blocos) == b"efg"
        assert resposta.cabecalho("content-range") == "bytes 4-6/7"
    base, (url, enviados) = falso.chamadas[0][1], falso.chamadas[1]
    assert url == URL and enviados == {**base, "Range": "bytes=4-"}
    linha = _registro(tmp_path)[1]
    assert (linha["status"], linha["bytes"], linha["cabecalhos"]) == (206, 3, trecho)


def test_fluxo_do_byte_zero_nao_envia_range(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(200, {}, [b"ok"]), (200, {}, [b"ok"])])
    with coletor.fluxo(URL) as resposta:
        list(resposta.blocos)
    with coletor.fluxo(URL, inicio=0) as resposta:
        list(resposta.blocos)
    assert falso.chamadas[1][1] == falso.chamadas[0][1] and "Range" not in falso.chamadas[1][1]


def test_fluxo_mantem_o_range_na_nova_tentativa_e_no_redirecionamento(tmp_path):
    coletor, falso = novo_fluxo(tmp_path, [(503, {}, []), (302, {"Location": "/novo.zip"}, []), (206, {}, [b"fim"])])
    with coletor.fluxo(URL, inicio=10) as resposta:
        assert resposta.url.endswith("/novo.zip") and b"".join(resposta.blocos) == b"fim"
    assert [enviados["Range"] for _, enviados in falso.chamadas] == ["bytes=10-"] * 3


@pytest.mark.parametrize("inicio", [-1, True, False, 1.0, "5", None])
def test_fluxo_recusa_inicio_que_nao_e_inteiro_natural_sem_rede(tmp_path, inicio):
    coletor, falso = novo_fluxo(tmp_path)
    with pytest.raises(ValueError, match="inteiro"):
        with coletor.fluxo(URL, inicio=inicio):
            pass
    assert falso.chamadas == [] and coletor.orcamento() == {}


def test_transporte_em_fluxo_urllib_le_aos_pedacos_sem_rede(monkeypatch):
    import urllib.error

    class Corpo:
        status = 200
        headers = {"Content-Length": "5"}

        def __init__(self):
            self.dados, self.leituras, self.fechado = b"abcde", [], False

        def read(self, quantidade):
            self.leituras.append(quantidade)
            parte, self.dados = self.dados[:quantidade], self.dados[quantidade:]
            return parte

        def close(self):
            self.fechado = True

    corpo = Corpo()
    respostas = [corpo, urllib.error.HTTPError(URL, 404, "x", {"A": "b"}, None), urllib.error.URLError("sem rede")]
    pedidos = []

    class Abridor:
        def open(self, pedido, timeout):
            pedidos.append((pedido.get_method(), pedido.full_url, timeout))
            resposta = respostas.pop(0)
            if isinstance(resposta, Exception):
                raise resposta
            return resposta

    monkeypatch.setattr(coleta.urllib.request, "build_opener", lambda *a: Abridor())
    status, cabecalhos, blocos, fechar = coleta.transporte_em_fluxo_urllib(URL, {}, 9, tamanho_do_bloco=2)
    assert (status, cabecalhos) == (200, {"Content-Length": "5"}) and corpo.leituras == []
    assert list(blocos) == [b"ab", b"cd", b"e"] and corpo.leituras == [2, 2, 2, 2]
    fechar()
    assert corpo.fechado
    status, cabecalhos, blocos, _ = coleta.transporte_em_fluxo_urllib(URL, {}, 9)
    assert (status, cabecalhos, list(blocos)) == (404, {"A": "b"}, [])
    status, _, blocos, _ = coleta.transporte_em_fluxo_urllib(URL, {}, 9)
    assert (status, list(blocos)) == (0, [])
    assert pedidos == [("GET", URL, 9)] * 3


class _AbridorQueFalha:
    """Abridor do urllib que levanta, na ordem, as exceções dadas e depois devolve `corpo`."""

    def __init__(self, erros, corpo=None):
        self.erros, self.corpo, self.aberturas = list(erros), corpo, 0

    def open(self, pedido, timeout):
        self.aberturas += 1
        if self.erros:
            raise self.erros.pop(0)
        return self.corpo


class _Corpo:
    status = 200
    headers = {"Content-Length": "2"}

    def __init__(self, dados=b"ok"):
        self.dados = dados

    def read(self, quantidade=None):
        parte, self.dados = (self.dados, b"") if quantidade is None else (self.dados[:quantidade], self.dados[quantidade:])
        return parte

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


@pytest.mark.parametrize("erro", [http.client.BadStatusLine("x"), http.client.IncompleteRead(b""),
                                  http.client.RemoteDisconnected("caiu")])
def test_excecao_do_http_na_abertura_vira_status_zero(monkeypatch, erro):
    monkeypatch.setattr(coleta.urllib.request, "build_opener", lambda *a: _AbridorQueFalha([erro]))
    status, cabecalhos, blocos, _ = coleta.transporte_em_fluxo_urllib(URL, {}, 9)
    assert (status, cabecalhos, list(blocos)) == (0, {}, [])
    monkeypatch.setattr(coleta.urllib.request, "build_opener", lambda *a: _AbridorQueFalha([erro]))
    status, _, corpo = coleta.transporte_urllib(URL, {}, 9)
    assert status == 0 and type(erro).__name__.encode() in corpo


def test_excecao_do_http_na_abertura_tem_nova_tentativa_e_registro(tmp_path, monkeypatch):
    abridor = _AbridorQueFalha([http.client.BadStatusLine("x")], _Corpo(b"zip"))
    monkeypatch.setattr(coleta.urllib.request, "build_opener", lambda *a: abridor)
    falso = FalsoFluxo([])
    coletor = coleta.Coletor(catalogo=CATALOGO, pasta_cache=tmp_path, transporte=None, dormir=falso.dormir,
                             relogio=falso.relogio)  # transporte em fluxo de verdade, com o abridor falso
    with coletor.fluxo(URL) as resposta:
        assert resposta.status == 200 and b"".join(resposta.blocos) == b"zip"
    assert abridor.aberturas == 2
    assert [linha["status"] for linha in _registro(tmp_path)] == [0, 200]
    assert coletor.orcamento()["fonte.exemplo.gov.br"]["requisicoes"] == 2
