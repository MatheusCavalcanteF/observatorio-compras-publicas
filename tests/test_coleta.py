"""Testes do cliente de coleta. Nenhum deles usa rede: o transporte é falso."""
import json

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
    demais = {d: f["teto"] for d, f in catalogo["fontes"].items()
              if d not in ("dadosabertos.compras.gov.br", "pncp.gov.br")}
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
