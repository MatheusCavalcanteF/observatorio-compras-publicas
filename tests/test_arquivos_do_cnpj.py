"""Testes da medição 14 (arquivos do CNPJ). Sem rede: as listagens e o zip são montados aqui."""
import io
import unicodedata
import zipfile

import pytest

from investigacao import arquivos_cnpj
from investigacao import m14_arquivos_do_cnpj as m14
from tests.compressao import FORA_DO_CONTRATO, conferir_recusa, recomprimir

TOKEN = "Ab12Cd34Ef56Gh7"
PASTA = m14.endereco_webdav(TOKEN, "Dados/Cadastros/CNPJ")


def resposta(href, pasta=False, tamanho=None, data="Sun, 16 Nov 2026 10:01:04 GMT", status="HTTP/1.1 200 OK",
             etag="&quot;abc123&quot;"):
    tipo = "<d:resourcetype><d:collection/></d:resourcetype>" if pasta else "<d:resourcetype/>"
    tam = f"<d:getcontentlength>{tamanho}</d:getcontentlength>" if tamanho is not None else ""
    return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{tipo}{tam}"
            f"<d:getlastmodified>{data}</d:getlastmodified><d:getetag>{etag}</d:getetag></d:prop>"
            f"<d:status>{status}</d:status></d:propstat>"
            f"<d:propstat><d:prop><oc:checksums/></d:prop><d:status>HTTP/1.1 404 Not Found</d:status></d:propstat>"
            f"</d:response>")


def listagem(*respostas):
    return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
            + "".join(respostas) + "</d:multistatus>").encode("utf-8")


BASE = f"/public.php/dav/files/{TOKEN}/Dados/Cadastros/CNPJ/"


def test_listagem_le_pastas_e_arquivos_sem_a_propria_pasta():
    corpo = listagem(resposta(BASE, pasta=True), resposta(BASE + "2026-11/", pasta=True),
                     resposta(BASE + "Empresas0.zip", tamanho=580989288))
    entradas = m14.ler_listagem(corpo, PASTA)
    assert [e["nome"] for e in entradas] == ["2026-11", "Empresas0.zip"]
    assert entradas[0]["pasta"] and not entradas[1]["pasta"]
    assert entradas[1]["bytes"] == 580989288
    assert entradas[1]["modificado_em"] == "2026-11-16T10:01:04Z"
    assert entradas[1]["etag"] == "abc123" and entradas[1]["soma"] is None


@pytest.mark.parametrize("na_listagem,lido", [
    ("&quot;abc123&quot;", "abc123"), ("abc123", "abc123"), ("W/&quot;abc123&quot;", 'W/"abc123"'), (" W/&quot;abc123&quot; ", 'W/"abc123"'),
    ("&quot;W/abc123&quot;", "W/abc123"), ("&quot;&quot;", None), ("W/&quot;&quot;", None), ("", None),
], ids=["forte", "sem-aspas", "fraco", "fraco-com-espaco", "forte-que-comeca-por-w", "vazio", "fraco-vazio", "ausente"])
def test_etag_da_listagem_fica_sem_aspa_solta_e_o_fraco_continua_marcado(na_listagem, lido):
    corpo = listagem(resposta(BASE, pasta=True), resposta(BASE + "a.zip", tamanho=1, etag=na_listagem))
    assert m14.ler_listagem(corpo, PASTA)[0]["etag"] == lido


def test_pasta_com_acento_codificada_na_url_e_aceita():
    pasta = m14.endereco_webdav(TOKEN, "Documentos/Técnicos")
    assert pasta.endswith("/Documentos/T%C3%A9cnicos/")
    base = f"/public.php/dav/files/{TOKEN}/Documentos/T%C3%A9cnicos/"
    entradas = m14.ler_listagem(listagem(resposta(base, pasta=True), resposta(base + "Split%20Payment/", pasta=True)), pasta)
    assert [e["nome"] for e in entradas] == ["Split Payment"]


def test_forma_unicode_decomposta_na_resposta_bate_com_a_composta_do_pedido():
    pasta = m14.endereco_webdav(TOKEN, "Técnicos")
    decomposto = unicodedata.normalize("NFD", "Técnicos")
    base = f"/public.php/dav/files/{TOKEN}/{decomposto}/"
    entradas = m14.ler_listagem(listagem(resposta(base, pasta=True), resposta(base + "a.pdf", tamanho=1)), pasta)
    assert [e["nome"] for e in entradas] == ["a.pdf"]


def test_listagem_com_declaracao_de_entidade_e_recusada():
    corpo = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><d:multistatus xmlns:d="DAV:"/>'
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_listagem(corpo, PASTA)


def test_entrada_fora_da_pasta_pedida_e_recusada():
    corpo = listagem(resposta(BASE, pasta=True), resposta(f"/public.php/dav/files/{TOKEN}/Outra/x.zip", tamanho=1))
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_listagem(corpo, PASTA)


@pytest.mark.parametrize("nome", ["%3Cscript%3E.zip", "a%22b.zip", "sub/arquivo.zip", "%0Anome.zip", "_oculto.zip"])
def test_nome_fora_do_padrao_e_recusado(nome):
    corpo = listagem(resposta(BASE, pasta=True), resposta(BASE + nome, tamanho=1))
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_listagem(corpo, PASTA)


def test_raiz_inesperada_e_xml_quebrado_sao_recusados():
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_listagem(b"<html><body>login</body></html>", PASTA)
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_listagem(b"<d:multistatus xmlns:d='DAV:'>", PASTA)


def test_data_ilegivel_e_recusada():
    corpo = listagem(resposta(BASE, pasta=True), resposta(BASE + "a.zip", tamanho=1, data="ontem"))
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_listagem(corpo, PASTA)


def test_entrada_sem_propriedades_validas_e_recusada():
    corpo = listagem(resposta(BASE, pasta=True), resposta(BASE + "a.zip", tamanho=1, status="HTTP/1.1 403 Forbidden"))
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_listagem(corpo, PASTA)


def test_token_sai_do_endereco_final_do_redirecionamento():
    assert m14.token_do_compartilhamento(f"https://arquivos.receitafederal.gov.br/index.php/s/{TOKEN}") == TOKEN
    for ruim in ["https://arquivos.receitafederal.gov.br/", f"https://arquivos.receitafederal.gov.br/index.php/s/{TOKEN}/x",
                 "https://arquivos.receitafederal.gov.br/index.php/s/a b"]:
        with pytest.raises(m14.ListagemInvalida):
            m14.token_do_compartilhamento(ruim)


def test_mes_mais_recente_ignora_arquivo_solto_e_pasta_com_outro_nome():
    entradas = [{"nome": "2026-10", "pasta": True}, {"nome": "2026-11", "pasta": True},
                {"nome": "2027-13", "pasta": True}, {"nome": "temp", "pasta": True},
                {"nome": "2026-12", "pasta": False}]
    assert m14.mes_mais_recente(entradas)["nome"] == "2026-11"
    with pytest.raises(m14.ListagemInvalida):
        m14.mes_mais_recente([{"nome": "cnpj.tar.gz", "pasta": False}])


def test_grupos_somam_tamanho_e_dizem_o_uso():
    arquivos = [{"nome": "Empresas0.zip", "bytes": 10}, {"nome": "Empresas1.zip", "bytes": 5},
                {"nome": "Simples.zip", "bytes": 7}, {"nome": "Socios3.zip", "bytes": 2},
                {"nome": "Cnaes.zip", "bytes": 1}, {"nome": "leia-me.txt", "bytes": 1}]
    grupos = {g["grupo"]: g for g in m14.resumir_arquivos(arquivos)}
    assert (grupos["Empresas"]["arquivos"], grupos["Empresas"]["bytes"]) == (2, 15)
    assert grupos["Socios"]["uso"].startswith("cruzamento") and "sem gravar nome" in grupos["Socios"]["uso"]
    assert grupos["Simples"]["uso"].startswith("cruzamento")
    assert grupos["outro"]["arquivos"] == 1


def zip_com(nome, conteudo: bytes, extra=None):
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w") as arquivo:
        arquivo.writestr(nome, conteudo)
        if extra:
            arquivo.writestr(*extra)
    return saida.getvalue()


def test_tabela_de_naturezas_em_latin1_e_lida():
    conteudo = '"2135";"Empresário (Individual)"\r\n"2062";"Sociedade Empresária Limitada"\r\n'.encode("latin-1")
    naturezas = m14.ler_naturezas(zip_com("F.K03200$Z.D51108.NATJUCSV", conteudo))
    assert naturezas == [{"codigo": "2135", "descricao": "Empresário (Individual)"},
                         {"codigo": "2062", "descricao": "Sociedade Empresária Limitada"}]


def test_tabela_de_naturezas_fora_do_padrao_e_recusada():
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_naturezas(b"isto nao e zip")
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_naturezas(zip_com("a.csv", b'"2135";"x"\n', extra=("b.csv", b"")))
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_naturezas(zip_com("a.csv", b'"codigo";"descricao"\n'))
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_naturezas(zip_com("a.csv", b"0" * (m14.LIMITE_TABELA + 1)))


def test_filtro_de_pessoa_pega_individual_unipessoal_pessoa_fisica_e_candidato():
    naturezas = [{"codigo": "2135", "descricao": "Empresário (Individual)"},
                 {"codigo": "2321", "descricao": "Sociedade Unipessoal de Advocacia"},
                 {"codigo": "4120", "descricao": "Produtor Rural (Pessoa Física)"},
                 {"codigo": "4090", "descricao": "Candidato a Cargo Político Eletivo"},
                 {"codigo": "2062", "descricao": "Sociedade Empresária Limitada"},
                 {"codigo": "2143", "descricao": "Cooperativa"}]
    assert [n["codigo"] for n in m14.naturezas_com_nome_de_pessoa(naturezas)] == ["2135", "2321", "4120", "4090"]


def test_declaracao_em_utf16_e_recusada_pelo_parser():
    """Uma busca nos bytes não acha "<!DOCTYPE" em UTF-16; o expat acha."""
    xml = ('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
           '<d:multistatus xmlns:d="DAV:"><d:response><d:href>&a;</d:href></d:response></d:multistatus>')
    corpo = xml.encode("utf-16")
    assert b"<!DOCTYPE" not in corpo
    with pytest.raises(m14.ListagemInvalida, match="declaração"):
        m14.ler_listagem(corpo, PASTA)
    sem_entidade = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x SYSTEM "http://exemplo.invalid/x.dtd"><x/>'
    with pytest.raises(m14.ListagemInvalida, match="declaração"):
        m14.ler_listagem(sem_entidade.encode("utf-16"), PASTA)


def test_listagem_valida_em_utf16_e_lida():
    texto = listagem(resposta(BASE, pasta=True), resposta(BASE + "a.zip", tamanho=3)).decode("utf-8")
    corpo = texto.replace('<?xml version="1.0"?>', '<?xml version="1.0" encoding="UTF-16"?>').encode("utf-16")
    assert [e["nome"] for e in m14.ler_listagem(corpo, PASTA)] == ["a.zip"]


def test_data_com_fuso_vira_utc_e_data_sem_fuso_e_recusada():
    corpo = listagem(resposta(BASE, pasta=True), resposta(BASE + "a.zip", tamanho=1, data="Sun, 16 Nov 2026 10:01:04 +0300"))
    assert m14.ler_listagem(corpo, PASTA)[0]["modificado_em"] == "2026-11-16T07:01:04Z"
    for sem_fuso in ["Sun, 16 Nov 2026 10:01:04 -0000", "Sun, 16 Nov 2026 10:01:04"]:
        corpo = listagem(resposta(BASE, pasta=True), resposta(BASE + "a.zip", tamanho=1, data=sem_fuso))
        with pytest.raises(m14.ListagemInvalida, match="fuso"):
            m14.ler_listagem(corpo, PASTA)


def test_propriedades_de_varios_propstat_200_sao_juntadas():
    entrada = (f"<d:response><d:href>{BASE}a.zip</d:href>"
               "<d:propstat><d:prop><d:resourcetype/><d:getetag>&quot;e1&quot;</d:getetag></d:prop>"
               "<d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
               "<d:propstat><d:prop><d:getcontentlength>42</d:getcontentlength>"
               "<d:getlastmodified>Sun, 16 Nov 2026 10:01:04 GMT</d:getlastmodified></d:prop>"
               "<d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
               "<d:propstat><d:prop><d:getcontentlength>99</d:getcontentlength></d:prop>"
               "<d:status>HTTP/1.1 404 Not Found</d:status></d:propstat></d:response>")
    [lida] = m14.ler_listagem(listagem(resposta(BASE, pasta=True), entrada), PASTA)
    assert (lida["bytes"], lida["etag"], lida["modificado_em"], lida["pasta"]) == (42, "e1", "2026-11-16T10:01:04Z", False)


def _troca(dados: bytes, posicao: int, novo: bytes) -> bytes:
    return dados[:posicao] + novo + dados[posicao + len(novo):]


def _posicao_do_central(dados: bytes) -> int:
    return dados.index(b"PK\x01\x02")


def test_zip_de_naturezas_corrompido_vira_listagem_invalida():
    conteudo = '"2135";"Empresário (Individual)"\r\n'.encode("latin-1") * 50
    dados = zip_com("n.csv", conteudo)
    # CRC errado no diretório central e no cabeçalho local.
    crc_errado = _troca(_troca(dados, 14, b"\x00\x00\x00\x00"), _posicao_do_central(dados) + 16, b"\x00\x00\x00\x00")
    # Dado compactado ilegível logo depois do cabeçalho local.
    deflate_quebrado = _troca(dados, 30 + len("n.csv"), b"\xff\xff\xff\xff")
    # Tamanho declarado menor que o real: o zipfile corta a leitura e o CRC não fecha.
    tamanho_falso = _troca(_troca(dados, 22, b"\x05\x00\x00\x00"), _posicao_do_central(dados) + 24, b"\x05\x00\x00\x00")
    for corrompido in (crc_errado, deflate_quebrado, tamanho_falso):
        with pytest.raises(m14.ListagemInvalida, match="ilegível"):
            m14.ler_naturezas(corrompido)


@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_tabela_em_outro_metodo_e_recusada_sem_abrir(monkeypatch, metodo, estragado):
    dados = recomprimir(zip_com("n.csv", b'"2135";"SEGREDO"\r\n' * 50), metodo, estragado)
    conferir_recusa(monkeypatch, lambda: m14.ler_naturezas(dados), m14.ListagemInvalida, "^Naturezas.zip ilegível: método de compressão fora do padrão$",
                    ["SEGREDO"])


def test_membro_maior_que_o_limite_e_recusado_mesmo_com_tamanho_falso(monkeypatch):
    monkeypatch.setattr(m14, "LIMITE_TABELA", 100)
    dados = zip_com("n.csv", b'"2135";"x"\r\n' * 50)
    central = _posicao_do_central(dados)
    falso = _troca(dados, central + 24, b"\x0a\x00\x00\x00")  # diretório central diz 10 bytes
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_naturezas(falso)


def test_tabela_de_naturezas_vazia_e_recusada():
    with pytest.raises(m14.ListagemInvalida, match="sem nenhuma linha"):
        m14.ler_naturezas(zip_com("n.csv", b""))
    with pytest.raises(m14.ListagemInvalida, match="sem nenhuma linha"):
        m14.ler_naturezas(zip_com("n.csv", b"\r\n\r\n"))


def test_tabela_de_qualificacoes_e_lida_e_filtrada():
    conteudo = ('"05";"Administrador"\r\n"22";"Sócio"\r\n"49";"Sócio-Administrador"\r\n'
                '"20";"Sociedade Consorciada"\r\n"65";"Titular Pessoa Física Residente ou Domiciliado no Brasil"\r\n'
                '"69";"Beneficiário Final"\r\n"74";"Sócio-Administrador Residente ou Domiciliado no Exterior"\r\n'
                ).encode("latin-1")
    qualificacoes = m14.ler_qualificacoes(zip_com("F.K03200$Z.D51108.QUALSCSV", conteudo))
    assert qualificacoes[1] == {"codigo": "22", "descricao": "Sócio"}
    assert [q["codigo"] for q in m14.qualificacoes_de_socio(qualificacoes)] == ["22", "49", "65", "74"]
    grupos = {g["grupo"]: g for g in m14.resumir_arquivos([{"nome": "Qualificacoes.zip", "bytes": 980}])}
    assert grupos["Qualificacoes"]["uso"].startswith("cruzamento")


def test_csv_ilegivel_na_tabela_vira_listagem_invalida():
    # Campo maior que o limite do módulo csv (131.072 caracteres).
    conteudo = b'"2135";"x"\r\n"2062";"' + b"x" * 200_000 + b'"\r\n'
    with pytest.raises(m14.ListagemInvalida, match="ilegível na linha 2"):
        m14.ler_naturezas(zip_com("n.csv", conteudo))


@pytest.mark.parametrize("conteudo", [b'"22";"S\xf3cio"\r\n"22";"Outro"\r\n', b'"\xb2\xb3";"x"\r\n', b'"12345";"x"\r\n'])
def test_tabela_com_codigo_repetido_ou_fora_do_padrao_e_recusada(conteudo):
    with pytest.raises(m14.ListagemInvalida):
        m14.ler_qualificacoes(zip_com("q.csv", conteudo))


def test_falha_ao_gravar_o_manifesto_preserva_o_anterior_e_nao_deixa_sobra(tmp_path, monkeypatch):
    caminho = tmp_path / "manifesto.json"
    arquivos_cnpj.gravar_manifesto(caminho, {"mes": "2026-10"})
    antes = caminho.read_bytes()

    def falhar(*_):
        raise PermissionError("arquivo em uso")
    monkeypatch.setattr(arquivos_cnpj.os, "replace", falhar)
    with pytest.raises(PermissionError, match="em uso"):
        arquivos_cnpj.gravar_manifesto(caminho, {"mes": "2026-11"})
    assert [item.name for item in tmp_path.iterdir()] == ["manifesto.json"] and caminho.read_bytes() == antes
