"""Parâmetros e passos do fluxo de publicação. As fontes são falsas e qualquer conexão é recusada."""
import copy
import json
import shutil
import socket
from collections import namedtuple
from urllib.parse import urlsplit

import pytest

from investigacao import coleta
from investigacao import privacidade as p
from observatorio import cnpj, coletar, ipca, publicar, referencias
from tests import ficticio
from tests.test_observatorio_anp_no_site import Anp
from tests.test_observatorio_cnpj import CPF_DE_SOCIO, MES, Receita, empresa, socio, zipado
from tests.test_observatorio_coletar import Fonte, _textos
from tests.test_observatorio_ipca import Ibge

ISSUES = "https://github.com/exemplo/observatorio/issues"
FORMULARIO = "https://formulario.exemplo.org/retirada?id=1"

# O que o runner entrega quando o formulário sai com os valores padrão e as variáveis do repositório não existem.
ENSAIO = {"CLASSES": "2340", "MES_CNPJ": MES, "SEM_CADASTRO": "false", "SEM_IPCA": "false", "INCLUIR_ANP": "false",
          "TETO_REQUISICOES": "200", "ACEITAR_QUEDA": "false", "PUBLICAR_SITE": "false", "PUBLICAR_RELEASE": "false", "TAG_RELEASE": "",
          "RELEASE_ANTERIOR": "", "CANAL_URL": "", "CANAL_RETIRADA_URL": "",
          "GITHUB_REPOSITORY": "exemplo/observatorio"}
PUBLICACAO = {**ENSAIO, "PUBLICAR_SITE": "true", "PUBLICAR_RELEASE": "true", "TAG_RELEASE": "dados-2026-12-23",
              "CANAL_URL": ISSUES, "CANAL_RETIRADA_URL": FORMULARIO}


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


# ---------- parâmetros aceitos ----------

def test_ensaio_usa_as_issues_do_repositorio_e_dispensa_o_canal_de_retirada():
    parametros = publicar.conferir(ENSAIO)
    assert parametros == publicar.Parametros(classes=(2340,), mes_cnpj=MES, teto=200, publicar_site=False, publicar_release=False,
                                             tag=None, canal=ISSUES, canal_retirada=None, release_anterior=None, com_ipca=True,
                                             com_anp=False)


def test_publicacao_com_os_dois_canais_e_tag():
    parametros = publicar.conferir(PUBLICACAO)
    assert (parametros.publicar_site, parametros.publicar_release, parametros.tag) == (True, True, "dados-2026-12-23")
    assert (parametros.canal, parametros.canal_retirada) == (ISSUES, FORMULARIO)


def test_ensaio_aproveita_os_canais_ja_configurados():
    parametros = publicar.conferir({**ENSAIO, "CANAL_URL": "https://exemplo.org/erros", "CANAL_RETIRADA_URL": FORMULARIO})
    assert (parametros.canal, parametros.canal_retirada) == ("https://exemplo.org/erros", FORMULARIO)


def test_release_sem_site_nao_exige_os_canais():
    parametros = publicar.conferir({**ENSAIO, "PUBLICAR_RELEASE": "true", "TAG_RELEASE": "dados-1"})
    assert (parametros.publicar_site, parametros.tag, parametros.canal, parametros.canal_retirada) == (False, "dados-1", ISSUES, None)


@pytest.mark.parametrize("texto,classes", [("2340", (2340,)), ("7510 8110", (7510, 8110)), ("  7510   8110 ", (7510, 8110))])
def test_classes_separadas_por_espaco(texto, classes):
    assert publicar.conferir({**ENSAIO, "CLASSES": texto}).classes == classes


@pytest.mark.parametrize("mes", ["", MES])
def test_sem_cadastro_dispensa_o_mes_e_ignora_o_que_veio(mes):
    assert publicar.conferir({**ENSAIO, "SEM_CADASTRO": "true", "MES_CNPJ": mes}).mes_cnpj is None


# ---------- parâmetros recusados ----------

INJECOES = ["; rm -rf /", "$(id)", "`id`", "2340; id", "2340 && id", "2340|id", "2340\nid", "2340\n", "2340\t7510", "--pasta", "-1",
            "2340 --depois-de-bloqueio", "$CLASSES", "*", "../dados", "'2340'", '"2340"', "2340,7510", "2.340", "٢٣٤٠", "²"]


@pytest.mark.parametrize("classes", ["", "   ", "0", "abc", "12345678901", "9" * 5000, *INJECOES])
def test_classes_invalidas_sao_recusadas(classes):
    with pytest.raises(publicar.ParametroInvalido, match="CLASSES"):
        publicar.conferir({**ENSAIO, "CLASSES": classes})


@pytest.mark.parametrize("mes", ["2026", "2026-1", "2026-13", "2026-00", "26-11", "2026/11", "2026-11-01", "../2026-11", "2026-11\n",
                                 " 2026-11", "2026-11; id", "$(id)", "--pasta", "٢٠٢٦-١١"])
@pytest.mark.parametrize("sem_cadastro", ["false", "true"])
def test_mes_invalido_e_recusado_ate_sem_cadastro(mes, sem_cadastro):
    with pytest.raises(publicar.ParametroInvalido, match="MES_CNPJ"):
        publicar.conferir({**ENSAIO, "MES_CNPJ": mes, "SEM_CADASTRO": sem_cadastro})


def test_mes_ausente_com_cadastro_e_recusado():
    with pytest.raises(publicar.ParametroInvalido, match="MES_CNPJ.*SEM_CADASTRO"):
        publicar.conferir({**ENSAIO, "MES_CNPJ": ""})


@pytest.mark.parametrize("teto", ["", "0", "-1", "+5", "1.5", "2e2", "1_000", "duzentos", "200\n", " 200", "200; id", "٢٠٠", "9" * 5000])
def test_teto_que_nao_e_inteiro_positivo_e_recusado(teto):
    with pytest.raises(publicar.ParametroInvalido, match="TETO_REQUISICOES"):
        publicar.conferir({**ENSAIO, "TETO_REQUISICOES": teto})


def test_teto_nao_passa_do_catalogo_de_fontes():
    maximo = coleta.carregar_catalogo()["fontes"][coletar.DOMINIO]["teto"]
    assert publicar.conferir({**ENSAIO, "TETO_REQUISICOES": str(maximo)}).teto == maximo
    with pytest.raises(publicar.ParametroInvalido, match=str(maximo)):
        publicar.conferir({**ENSAIO, "TETO_REQUISICOES": str(maximo + 1)})


def test_sem_ipca_e_uma_escolha_de_quem_dispara():
    assert publicar.conferir({**PUBLICACAO, "SEM_IPCA": "true"}).com_ipca is False


def test_anp_so_entra_se_pedida():
    assert publicar.conferir(PUBLICACAO).com_anp is False
    assert publicar.conferir({**ENSAIO, "INCLUIR_ANP": "true"}).com_anp is True


@pytest.mark.parametrize("nome", ["SEM_CADASTRO", "SEM_IPCA", "INCLUIR_ANP", "ACEITAR_QUEDA", "PUBLICAR_SITE", "PUBLICAR_RELEASE"])
@pytest.mark.parametrize("valor", ["", "True", "1", "sim", "true\n", "false; id"])
def test_trava_que_nao_e_true_nem_false_e_recusada(nome, valor):
    with pytest.raises(publicar.ParametroInvalido, match=nome):
        publicar.conferir({**PUBLICACAO, nome: valor})


def test_release_sem_tag_e_recusada():
    with pytest.raises(publicar.ParametroInvalido, match="TAG_RELEASE"):
        publicar.conferir({**PUBLICACAO, "TAG_RELEASE": ""})


# As que começam com hífen virariam opção do gh; as demais do fim da lista o Git não aceita como nome de tag.
@pytest.mark.parametrize("tag", [" ", "dados 1", "dados/1", "../dados", "dados;id", "$(id)", "`id`", "$RELEASE_ANTERIOR", "dados\n",
                                 "dados\nid", "dados\r", "dados#1", "dádos", "a&b", "a|b", "*", "'a'", '"a"', "--draft", "--dir", "-R",
                                 "-", ".dados", "..", "dados..1", "dados.", "dados.lock"])
@pytest.mark.parametrize("nome", ["TAG_RELEASE", "RELEASE_ANTERIOR"])
@pytest.mark.parametrize("publicar_release", ["true", "false"])
def test_tag_invalida_e_recusada_mesmo_no_ensaio(nome, tag, publicar_release):
    with pytest.raises(publicar.ParametroInvalido, match=nome):
        publicar.conferir({**PUBLICACAO, nome: tag, "PUBLICAR_RELEASE": publicar_release})


def test_versao_anterior_e_opcional_e_vale_no_ensaio():
    assert publicar.conferir(PUBLICACAO).release_anterior is None
    for ambiente in (ENSAIO, PUBLICACAO):
        assert publicar.conferir({**ambiente, "RELEASE_ANTERIOR": "dados-2026-11-30"}).release_anterior == "dados-2026-11-30"


def test_versao_nova_nao_pode_ter_a_tag_da_anterior():
    iguais = {"TAG_RELEASE": "dados-1", "RELEASE_ANTERIOR": "dados-1"}
    with pytest.raises(publicar.ParametroInvalido, match="TAG_RELEASE.*RELEASE_ANTERIOR"):
        publicar.conferir({**PUBLICACAO, **iguais})
    assert publicar.conferir({**ENSAIO, **iguais}).release_anterior == "dados-1"  # sem criar versão, não há conflito


@pytest.mark.parametrize("nome", ["CANAL_URL", "CANAL_RETIRADA_URL"])
def test_site_sem_um_dos_canais_e_recusado(nome):
    with pytest.raises(publicar.ParametroInvalido, match=nome):
        publicar.conferir({**PUBLICACAO, nome: ""})


@pytest.mark.parametrize("nome", ["CANAL_URL", "CANAL_RETIRADA_URL"])
@pytest.mark.parametrize("canal", ["http://exemplo.org", "javascript:alert(1)", "mailto:a@exemplo.org", "exemplo.org", "https://",
                                   "https://exemplo.org/ x", "https://exemplo.org/\"x", "https://exemplo.org/$(id)",
                                   "https://exemplo.org/\n", "https://usuario@exemplo.org/", " https://exemplo.org"])
@pytest.mark.parametrize("ambiente", [ENSAIO, PUBLICACAO], ids=["ensaio", "publicacao"])
def test_canal_que_nao_e_https_simples_e_recusado(nome, canal, ambiente):
    with pytest.raises(publicar.ParametroInvalido, match=nome):
        publicar.conferir({**ambiente, nome: canal})


@pytest.mark.parametrize("retirada", [
    ISSUES, f"{ISSUES}/", f"{ISSUES}/new", f"{ISSUES}?q=1", f"{ISSUES}/new?template=retirada.yml", ISSUES.replace("github", "GitHub"),
    "https://www.github.com/exemplo/observatorio/issues", "https://github.com./exemplo/observatorio/issues",
    "https://github.com//exemplo/observatorio/issues", "https://github.com/exemplo/observatorio/%69ssues",
    "https://github.com/outro/repositorio/issues", "https://github.com/exemplo/observatorio/discussions", "https://github.com"])
def test_retirada_em_pagina_publica_do_github_e_recusada(retirada):
    with pytest.raises(publicar.ParametroInvalido, match="CANAL_RETIRADA_URL.*privado"):
        publicar.conferir({**PUBLICACAO, "CANAL_RETIRADA_URL": retirada})


@pytest.mark.parametrize("retirada", ["https://exemplo.org/github.com/issues", "https://naogithub.com/issues", FORMULARIO])
def test_formulario_fora_do_github_e_aceito(retirada):
    assert publicar.conferir({**PUBLICACAO, "CANAL_RETIRADA_URL": retirada}).canal_retirada == retirada


@pytest.mark.parametrize("repositorio", ["", "observatorio", "a/b/c", "a b/c", "a/b\n", "a/$(id)"])
def test_ensaio_sem_canal_precisa_do_nome_do_repositorio(repositorio):
    with pytest.raises(publicar.ParametroInvalido, match="GITHUB_REPOSITORY"):
        publicar.conferir({**ENSAIO, "GITHUB_REPOSITORY": repositorio})


@pytest.mark.parametrize("nome", [nome for nome in ENSAIO if nome not in ("GITHUB_REPOSITORY", "TAG_RELEASE", "RELEASE_ANTERIOR")])
def test_variavel_que_o_fluxo_deixou_de_passar_nao_vira_padrao(nome):
    ambiente = {chave: valor for chave, valor in PUBLICACAO.items() if chave != nome}
    with pytest.raises(publicar.ParametroInvalido, match=nome):
        publicar.conferir(ambiente)


# ---------- comandos ----------

DA_COLETA = ["--coleta", str(publicar.COLETA)]


def _argumentos(ambiente: dict) -> dict[str, list[tuple[str, list[str]]]]:
    return {passo: [(modulo.__name__, argumentos) for modulo, argumentos in lista]
            for passo, lista in publicar.comandos(publicar.conferir(ambiente)).items()}


def test_comandos_com_cadastro_e_os_dois_canais():
    do_mes = ["--cnpj", str(cnpj.pasta_do_mes(MES))]
    assert _argumentos({**PUBLICACAO, "CLASSES": "7510 8110"}) == {
        "ipca": [("observatorio.ipca", ["baixar", "--saida", str(publicar.IPCA)])], "anp": [],
        "coletar": [("observatorio.coletar", ["coletar", "--pasta", str(publicar.COLETA), "--teto", "200", "--classe", "7510", "8110"])],
        "cadastro": [("observatorio.cnpj", ["baixar", "--mes", MES]),
                     ("observatorio.cnpj", ["atualizar-socios", "--mes", MES, *DA_COLETA])],
        "gerar": [("observatorio.gerar", [*DA_COLETA, *do_mes, "--ipca", str(publicar.IPCA), "--saida", str(publicar.SITE), "--canal", ISSUES,
                                          "--canal-retirada", FORMULARIO])],
        "preparar-release": [("observatorio.coletar", ["preparar-release", "--site", str(publicar.SITE), "--destino",
                                                       str(publicar.RELEASE), *DA_COLETA, *do_mes])]}


def test_comandos_sem_cadastro_nao_vao_a_receita():
    feitos = _argumentos({**ENSAIO, "SEM_CADASTRO": "true", "MES_CNPJ": MES})
    assert feitos["cadastro"] == []
    assert feitos["gerar"] == [("observatorio.gerar", [*DA_COLETA, "--sem-cadastro", "--ipca", str(publicar.IPCA), "--saida", str(publicar.SITE),
                                                          "--canal", ISSUES])]
    assert feitos["preparar-release"][0][1][-1] == "--sem-cadastro"


def test_sem_ipca_nao_ha_pedido_ao_ibge_nem_correcao():
    com, sem = _argumentos(PUBLICACAO), _argumentos({**PUBLICACAO, "SEM_IPCA": "true"})
    assert sem["ipca"] == [] and "ipca" not in str(sem["gerar"])
    assert {passo: com[passo] for passo in com if passo not in ("ipca", "gerar")} == {
        passo: sem[passo] for passo in sem if passo not in ("ipca", "gerar")}
    assert "ipca" not in str(com["preparar-release"])  # os anexos não têm nada da série


def test_com_a_anp_so_mudam_o_passo_dela_e_a_geracao():
    sem, com = _argumentos(PUBLICACAO), _argumentos({**PUBLICACAO, "INCLUIR_ANP": "true"})
    assert com["anp"] == [("observatorio.referencias", ["baixar-anp", "--pasta", str(publicar.ANP.with_suffix("")), "--saida", str(publicar.ANP)])]
    (_, da_geracao), = com["gerar"]
    inicio = da_geracao.index("--anp")
    assert da_geracao[inicio + 1] == str(publicar.ANP) and da_geracao[:inicio] + da_geracao[inicio + 2:] == sem["gerar"][0][1]
    assert {passo: com[passo] for passo in com if passo not in ("anp", "gerar")} == {
        passo: sem[passo] for passo in sem if passo not in ("anp", "gerar")}  # os anexos não têm nada dela


def test_endereco_do_site_e_opcional_e_so_vai_para_a_geracao():
    """Sem a variável no repositório, o runner passa um texto vazio, e nada muda."""
    sem, vazio = _argumentos(PUBLICACAO), _argumentos({**PUBLICACAO, "URL_BASE": ""})
    com = _argumentos({**PUBLICACAO, "URL_BASE": "https://Exemplo.github.io/observatorio/"})
    assert sem == vazio and "--url-base" not in str(sem)
    (_, da_geracao), = com["gerar"]
    inicio = da_geracao.index("--url-base")
    assert da_geracao[inicio + 1] == "https://exemplo.github.io/observatorio"
    assert da_geracao[:inicio] + da_geracao[inicio + 2:] == sem["gerar"][0][1]
    assert {passo: com[passo] for passo in com if passo != "gerar"} == {passo: sem[passo] for passo in sem if passo != "gerar"}


@pytest.mark.parametrize("endereco", ["http://exemplo.org", "javascript:alert(1)", "exemplo.org", "https://exemplo.org/?a=1",
                                      "https://exemplo.org/$(id)", "https://exemplo.org/\n::error::x", " https://exemplo.org"])
def test_endereco_do_site_errado_para_a_rodada_sem_mostrar_o_valor(endereco, capsys):
    assert publicar.main(["ipca"], {**PUBLICACAO, "URL_BASE": endereco}) == coletar.SAIDA_ERRO
    erro = capsys.readouterr().err
    assert "URL_BASE" in erro and endereco.strip() not in erro and "::" not in erro


def test_responsavel_e_opcional_e_so_vai_para_a_geracao():
    sem, vazio = _argumentos(PUBLICACAO), _argumentos({**PUBLICACAO, "RESPONSAVEL": ""})
    com = _argumentos({**PUBLICACAO, "RESPONSAVEL": "  Projeto Exemplo (contato)  "})
    assert sem == vazio and "--responsavel" not in str(sem)
    (_, da_geracao), = com["gerar"]
    inicio = da_geracao.index("--responsavel")
    assert da_geracao[inicio + 1] == "Projeto Exemplo (contato)"
    assert da_geracao[:inicio] + da_geracao[inicio + 2:] == sem["gerar"][0][1]
    assert {passo: com[passo] for passo in com if passo != "gerar"} == {passo: sem[passo] for passo in sem if passo != "gerar"}


@pytest.mark.parametrize("valor", ["   ", "Projeto\n::error::injetado", "Projeto\rOutro", "Projeto\tOutro", "a\x00b", "a\x7fb", "x" * 201])
def test_responsavel_invalido_para_a_rodada_sem_mostrar_o_valor(valor, capsys):
    with pytest.raises(publicar.ParametroInvalido, match="RESPONSAVEL") as exc:
        publicar.conferir({**PUBLICACAO, "RESPONSAVEL": valor})
    assert valor not in str(exc.value)
    assert publicar.main(["validar"], {**PUBLICACAO, "RESPONSAVEL": valor}) == coletar.SAIDA_ERRO
    saida = capsys.readouterr()
    assert "RESPONSAVEL" in saida.err and "injetado" not in saida.err + saida.out and "::" not in saida.err + saida.out
    if valor.strip():
        assert valor.strip() not in saida.err + saida.out


def test_workflow_publicar_passa_responsavel_e_mantem_travas_desligadas():
    import re

    workflow = (coletar.RAIZ / ".github" / "workflows" / "publicar.yml").read_text(encoding="utf-8")
    assert "RESPONSAVEL: ${{ vars.RESPONSAVEL }}" in workflow
    for trava in ("publicar_site", "publicar_release", "incluir_anp"):
        bloco = re.split(r"\n      (?=\S)", workflow.split(f"\n      {trava}:\n", 1)[1], maxsplit=1)[0]
        assert "default: false" in bloco


def test_versao_anterior_vai_para_o_cruzamento_a_geracao_e_os_anexos():
    base = ["--base-release", str(publicar.RELEASE_ANTERIOR)]
    sem, com = _argumentos(PUBLICACAO), _argumentos({**PUBLICACAO, "RELEASE_ANTERIOR": "dados-1"})
    for passo in ("cadastro", "gerar", "preparar-release"):
        _, argumentos = com[passo][-1]
        assert "--base-release" not in str(sem[passo])
        inicio = argumentos.index("--base-release")
        assert argumentos[inicio:inicio + 2] == base
        assert argumentos[:inicio] + argumentos[inicio + 2:] == sem[passo][-1][1]
    assert com["cadastro"][-1][1][0] == "atualizar-socios"
    assert (com["coletar"][:-1], com["cadastro"][:-1]) == (sem["coletar"], sem["cadastro"][:-1])  # a coleta e o download não mudam
    assert com["coletar"][-1] == ("observatorio.coletar", ["comparar", "--pasta", str(publicar.COLETA), *base])
    assert _argumentos({**PUBLICACAO, "RELEASE_ANTERIOR": "dados-1", "SEM_CADASTRO": "true"})["cadastro"] == []
    assert "dados-1" not in str(com)
    assert publicar.RELEASE_ANTERIOR == coletar.RAIZ / "build" / "release-anterior"


def test_a_coleta_bruta_fica_em_dados_e_as_saidas_fora_dela():
    assert publicar.IPCA == coletar.RAIZ / "dados" / "ipca_workflow.json" == ipca._conferir_saida(publicar.IPCA)
    assert publicar.ANP == coletar.RAIZ / "dados" / "anp_workflow.json"
    assert publicar.COLETA == coletar.RAIZ / "dados" / "coleta_workflow" == coletar._conferir_pasta(publicar.COLETA)
    assert (publicar.SITE, publicar.RELEASE) == (coletar.RAIZ / "build" / "site", coletar.RAIZ / "build" / "release")


# ---------- linha de comando ----------

def test_validar_mostra_os_parametros_aceitos(capsys):
    assert publicar.main(["validar"], PUBLICACAO) == 0
    assert json.loads(capsys.readouterr().out) == {
        "classes": [2340], "mes_cnpj": MES, "teto": 200, "aceitar_queda": False, "publicar_site": True, "publicar_release": True, "tag": "dados-2026-12-23",
        "canal": ISSUES, "canal_retirada": FORMULARIO, "release_anterior": None, "com_ipca": True,
        "com_anp": False, "url_base": None, "responsavel": None, "verificacao_google": None}


@pytest.mark.parametrize("passo", ["validar", *publicar.PASSOS])
def test_parametro_recusado_para_qualquer_passo_e_nao_volta_para_o_log(passo, capsys, monkeypatch):
    monkeypatch.setattr(publicar, "comandos", lambda parametros: pytest.fail("montou os comandos antes de conferir"))
    # Uma linha começada por "::" no log seria lida pelo runner como comando.
    assert publicar.main([passo], {**ENSAIO, "CLASSES": "2340\n::error::injetado"}) == coletar.SAIDA_ERRO
    saida = capsys.readouterr()
    assert "CLASSES" in saida.err and "injetado" not in saida.err + saida.out and "::" not in saida.err + saida.out


def test_comando_que_falha_interrompe_o_passo(capsys, monkeypatch):
    chamados = []
    monkeypatch.setattr(cnpj, "main", lambda argumentos: chamados.append(argumentos[0]) or coletar.SAIDA_ERRO)
    monkeypatch.setattr(publicar.time, "sleep", lambda segundos: pytest.fail("esperou para repetir um erro que não passa"))
    assert publicar.main(["cadastro"], ENSAIO) == coletar.SAIDA_ERRO and chamados == ["baixar"]


# ---------- os passos do job, na ordem, com as fontes falsas ----------

@pytest.fixture
def runner(tmp_path, monkeypatch):
    """As quatro fontes em memória e as pastas do fluxo dentro de tmp_path."""
    compras, receita, ibge, anp = Fonte(), Receita(), Ibge(), Anp()
    por_dominio = {coletar.DOMINIO: compras, ipca.DOMINIO: ibge, cnpj.DOMINIO: receita.transporte, referencias.DOMINIO: anp.pagina}

    def transporte(url, *resto, **pedido):
        return por_dominio[urlsplit(url).hostname](url, *resto, **pedido)
    monkeypatch.setattr(coletar, "transporte_urllib", transporte)

    def em_fluxo(url, *resto):
        return (anp if urlsplit(url).hostname == referencias.DOMINIO else receita).em_fluxo(url, *resto)
    monkeypatch.setattr(coletar, "transporte_em_fluxo_urllib", em_fluxo)
    monkeypatch.setattr(coletar.time, "sleep", lambda segundos: None)
    monkeypatch.setattr(cnpj, "PASTA_DESTINO", tmp_path / "cnpj")
    monkeypatch.setattr(cnpj.shutil, "disk_usage", lambda pasta: namedtuple("uso", "total used free")(10**12, 0, 10**12))
    for nome, pasta in (("IPCA", "ipca.json"), ("ANP", "anp.json"), ("COLETA", "coleta"), ("SITE", "site"), ("RELEASE", "release"),
                        ("RELEASE_ANTERIOR", "release-anterior")):
        monkeypatch.setattr(publicar, nome, tmp_path / pasta)
    return namedtuple("Runner", "pasta compras receita ibge anp")(tmp_path, compras, receita, ibge, anp)


def _rodar_o_job(ambiente: dict, pasta) -> None:
    for passo in ("validar", *publicar.PASSOS):
        assert publicar.main([passo], ambiente) == 0, passo
    assert coletar.main(["verificar-release", str(pasta / "release")]) == 0


def _segredos_em(texto: str) -> list[str]:
    segredos = (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, CPF_DE_SOCIO)
    return [segredo for segredo in segredos if segredo in texto.upper()]


def test_publicacao_de_ponta_a_ponta_com_cadastro(runner, capsys):
    _rodar_o_job({**PUBLICACAO, "CLASSES": "7510 8110"}, runner.pasta)
    saida = capsys.readouterr()
    assert not _segredos_em(saida.out + saida.err)
    indice = json.loads((runner.pasta / "release" / coletar.INDICE).read_text(encoding="utf-8"))
    assert indice["cadastro_do_cnpj"] == MES
    for publicada in ("site", "release"):
        texto = _textos(runner.pasta / publicada)
        assert "DISTRIBUIDORA MODELO LTDA" in texto and not _segredos_em(texto)
    metodologia = (runner.pasta / "site" / "metodologia.html").read_text(encoding="utf-8")
    assert ISSUES in metodologia and FORMULARIO in metodologia and "ainda não publicada" not in metodologia
    # Um pedido ao IBGE, e os preços corrigidos na página.
    assert len(runner.ibge.pedidos) == 1 and "Corrigidos pelo IPCA para 11/2026" in (
        runner.pasta / "site" / "material" / "500.html").read_text(encoding="utf-8")
    assert not [a.name for a in (runner.pasta / "release").iterdir() if "ipca" in a.name]


@pytest.mark.parametrize("falha,codigo", [({"status": [500] * 9}, coletar.SAIDA_RETOMAVEL), ({"status": [403] * 3}, coletar.SAIDA_ERRO),
                                          ({"corpo": b"[]"}, coletar.SAIDA_ERRO)], ids=["fora-do-ar", "bloqueio", "serie-ruim"])
def test_ibge_que_falha_para_a_rodada_antes_das_outras_fontes(runner, capsys, falha, codigo):
    """O site não perde os valores corrigidos em silêncio. Quem dispara pode dispensar a série."""
    vars(runner.ibge).update(falha)
    assert publicar.main(["ipca"], PUBLICACAO) == codigo and capsys.readouterr().err
    assert not (runner.pasta / "ipca.json").exists() and runner.compras.pedidos == [] and runner.receita.pedidos == []
    pedidos = len(runner.ibge.pedidos)
    _rodar_o_job({**PUBLICACAO, "CLASSES": "7510", "SEM_IPCA": "true"}, runner.pasta)
    assert len(runner.ibge.pedidos) == pedidos and "sem a série do IPCA" in capsys.readouterr().err
    assert "IPCA" not in (runner.pasta / "site" / "material" / "500.html").read_text(encoding="utf-8")


def test_rodada_com_a_anp_de_ponta_a_ponta(runner, capsys):
    _rodar_o_job({**PUBLICACAO, "CLASSES": "7510", "INCLUIR_ANP": "true"}, runner.pasta)
    capsys.readouterr()
    assert runner.anp.pedidos and (runner.pasta / "site" / "dados" / "anp.json").is_file()
    assert 'id="anp"' in (runner.pasta / "site" / "metodologia.html").read_text(encoding="utf-8")
    assert not [a.name for a in (runner.pasta / "release").iterdir() if "anp" in a.name]
    assert not runner.anp.segredos_em(_textos(runner.pasta / "site"))


def test_sem_pedir_nao_ha_pedido_a_anp(runner, capsys):
    _rodar_o_job({**PUBLICACAO, "CLASSES": "7510"}, runner.pasta)
    assert runner.anp.pedidos == [] and "sem os preços de bomba" in capsys.readouterr().err
    assert "ANP" not in _textos(runner.pasta / "site")


@pytest.mark.parametrize("falha,codigo", [({"status": 500}, coletar.SAIDA_RETOMAVEL), ({"status": 403}, coletar.SAIDA_ERRO),
                                          ({"status_do_arquivo": 404}, coletar.SAIDA_RETOMAVEL), ({"preco": "zero"}, coletar.SAIDA_ERRO)],
                         ids=["fora-do-ar", "bloqueio", "arquivo-que-falta", "contrato"])
def test_anp_que_falha_para_a_rodada_antes_das_outras_fontes(runner, capsys, falha, codigo):
    vars(runner.anp).update(falha)
    assert publicar.main(["anp"], {**PUBLICACAO, "INCLUIR_ANP": "true"}) == codigo and capsys.readouterr().err
    assert not (runner.pasta / "anp.json").exists() and runner.compras.pedidos == [] and runner.receita.pedidos == []


def test_ensaio_de_ponta_a_ponta_sem_cadastro(runner, capsys):
    _rodar_o_job({**ENSAIO, "CLASSES": "7510", "MES_CNPJ": "", "SEM_CADASTRO": "true"}, runner.pasta)
    capsys.readouterr()
    assert runner.receita.pedidos == [] and not (runner.pasta / "cnpj").exists()
    medidas = json.loads((runner.pasta / "site-medidas.json").read_text(encoding="utf-8"))
    assert medidas["cadastro_do_cnpj"] is None and p.PESSOA_JURIDICA not in medidas["registros_por_classe_de_fornecedor"]
    assert not _segredos_em(_textos(runner.pasta / "site"))
    # A página do ensaio avisa que falta o formulário privado.
    assert "ainda não publicada" in (runner.pasta / "site" / "metodologia.html").read_text(encoding="utf-8")


def test_duas_publicacoes_acumulam_as_classes(runner, capsys):
    """A segunda rodada parte só dos anexos da primeira: o runner não guarda a coleta bruta."""
    _rodar_o_job({**PUBLICACAO, "CLASSES": "7510"}, runner.pasta)
    (runner.pasta / "release").rename(runner.pasta / "release-anterior")
    for nome in ("coleta", "site"):
        shutil.rmtree(runner.pasta / nome)
    runner.compras.pedidos.clear()
    _rodar_o_job({**PUBLICACAO, "CLASSES": "8110", "TAG_RELEASE": "dados-2", "RELEASE_ANTERIOR": "dados-1"}, runner.pasta)
    saida = capsys.readouterr()
    assert not _segredos_em(saida.out + saida.err)
    assert "classe-7510" not in str(runner.compras.pedidos) and "pdm-500" not in str(runner.compras.pedidos)
    manifesto = json.loads((runner.pasta / "site" / "dados" / "manifesto.json").read_text(encoding="utf-8"))
    assert {c["classe"]: (c["origem"], c["registros"]) for c in manifesto["classes"]} == {
        7510: ("versão anterior", 58), 8110: ("coleta", 3)}
    for publicada in ("site", "release"):
        assert not _segredos_em(_textos(runner.pasta / publicada))
    assert {a.stem for a in (runner.pasta / "site" / "material").iterdir()} == {"500", "600"}


def test_segunda_publicacao_confere_no_cadastro_novo_quem_so_esta_na_classe_mantida(runner, capsys):
    """Entre uma e outra, a indústria passou a ter um sócio só. A segunda rodada nem coleta a classe em que ela vende."""
    _rodar_o_job({**PUBLICACAO, "CLASSES": "7510"}, runner.pasta)
    assert ficticio.INDUSTRIA in _textos(runner.pasta / "site")
    (runner.pasta / "release").rename(runner.pasta / "release-anterior")
    for nome in ("coleta", "site", "cnpj"):
        shutil.rmtree(runner.pasta / nome)
    receita = runner.receita.arquivos
    receita["Empresas2.zip"] = zipado([empresa("22333444", "2062", "INDUSTRIA EXEMPLO LTDA")])
    receita["Socios2.zip"] = zipado([socio("22333444")])
    capsys.readouterr()
    _rodar_o_job({**PUBLICACAO, "CLASSES": "8110", "TAG_RELEASE": "dados-2", "RELEASE_ANTERIOR": "dados-1"}, runner.pasta)
    saida = capsys.readouterr()
    assert "INDUSTRIA" not in (saida.out + saida.err).upper()
    for publicada in ("site", "release"):
        texto = _textos(runner.pasta / publicada).upper()
        assert ficticio.INDUSTRIA not in texto and "INDUSTRIA" not in texto and "DISTRIBUIDORA MODELO LTDA" in texto
        assert not _segredos_em(texto)


@pytest.mark.parametrize("passo", ["coletar", "gerar"])
def test_versao_anterior_que_nao_foi_baixada_para_antes_da_rede(runner, passo):
    ambiente = {**ENSAIO, "CLASSES": "7510", "SEM_CADASTRO": "true", "SEM_IPCA": "true", "RELEASE_ANTERIOR": "dados-1"}
    with pytest.raises(coletar.ReleaseInvalido):
        publicar.main([passo], ambiente)
    assert runner.compras.pedidos == [] and not (runner.pasta / "site").exists()


def test_versao_feita_com_retiradas_para_antes_da_rede(runner, capsys):
    """O runner não tem o arquivo de pedidos. Sem ele, a classe coletada de novo traria os nomes de volta."""
    _rodar_o_job({**PUBLICACAO, "CLASSES": "7510"}, runner.pasta)
    (runner.pasta / "release").rename(runner.pasta / "release-anterior")
    classes = runner.pasta / "release-anterior" / "acervo-classes.json"
    classes.write_text(classes.read_text(encoding="utf-8").replace('"retiradas":false', '"retiradas":true'), encoding="utf-8")
    runner.compras.pedidos.clear()
    capsys.readouterr()
    pedidos = len(runner.ibge.pedidos), len(runner.receita.pedidos)
    for passo in ("ipca", "anp", "coletar", "cadastro"):  # a série é o primeiro pedido da rodada: nem ela é baixada
        ambiente = {**PUBLICACAO, "CLASSES": "7510", "INCLUIR_ANP": "true", "RELEASE_ANTERIOR": "dados-1"}
        assert publicar.main([passo], ambiente) == coletar.SAIDA_ERRO
        assert "--retiradas" in capsys.readouterr().err
    assert runner.compras.pedidos == runner.anp.pedidos == [] and (len(runner.ibge.pedidos), len(runner.receita.pedidos)) == pedidos


@pytest.mark.parametrize("retiradas,chamados,codigo", [(True, [], coletar.SAIDA_ERRO), (False, ["baixar", "atualizar-socios"], 0)])
def test_cadastro_sozinho_confere_a_versao_anterior_antes_da_receita(runner, monkeypatch, capsys, retiradas, chamados, codigo):
    feitos = []
    monkeypatch.setattr(cnpj, "main", lambda argumentos: feitos.append(argumentos[0]) or 0)
    anterior = runner.pasta / "release-anterior"
    anterior.mkdir()
    (anterior / "acervo-classes.json").write_text(json.dumps({"retiradas": retiradas}), encoding="utf-8")
    assert publicar.main(["cadastro"], {**PUBLICACAO, "RELEASE_ANTERIOR": "dados-1"}) == codigo
    assert feitos == chamados and runner.receita.pedidos == []
    assert ("--retiradas" in capsys.readouterr().err) is retiradas


# ---------- fonte que falha no meio ----------

@pytest.fixture
def esperas(runner, monkeypatch):
    """As pausas entre as rodadas de um passo, sem as curtas dos clientes."""
    lista = []
    monkeypatch.setattr(publicar.time, "sleep", lambda segundos: lista.append(segundos) if segundos >= 60 else None)
    return lista


SEM_CADASTRO = {**ENSAIO, "CLASSES": "7510 8110", "SEM_CADASTRO": "true"}


def test_coleta_retoma_sozinha_de_onde_parou(runner, esperas, capsys):
    """Em 29/12/2026 a fonte respondeu 400 à lista de uma classe, 11 segundos depois do pedido, e a mesma consulta voltou a funcionar em seguida."""
    runner.compras.falhas[("classe-8110", 1)] = [400]
    runner.compras.falhas[("pdm-600", 1)] = [500] * 3
    assert publicar.main(["coletar"], SEM_CADASTRO) == 0 and esperas == [60, 300]
    assert runner.compras.pedidos.count(("pdm-500", 1)) == 1  # o que já estava na pasta não é pedido de novo
    assert capsys.readouterr().err.count("de onde parou, em") == 2


def test_fonte_fora_do_ar_para_depois_de_tres_rodadas(runner, esperas):
    runner.compras.falhas[("classe-7510", 1)] = [500] * 100
    assert publicar.main(["coletar"], SEM_CADASTRO) == coletar.SAIDA_RETOMAVEL
    assert esperas == [60, 300] and len(runner.compras.pedidos) == 3 * 3


def test_retomar_nao_rende_um_teto_novo(runner, esperas):
    runner.compras.falhas[("classe-7510", 1)] = [500] * 100
    assert publicar.main(["coletar"], {**SEM_CADASTRO, "TETO_REQUISICOES": "4"}) == coletar.SAIDA_RETOMAVEL
    assert len(runner.compras.pedidos) == 4 and esperas == [60]


def test_cadastro_repete_so_o_programa_que_parou(runner, esperas, monkeypatch):
    chamados, codigos = [], [coletar.SAIDA_RETOMAVEL, 0, 0]
    monkeypatch.setattr(cnpj, "main", lambda argumentos: chamados.append(argumentos[0]) or codigos.pop(0))
    assert publicar.main(["cadastro"], ENSAIO) == 0 and chamados == ["baixar", "baixar", "atualizar-socios"] and esperas == [60]


def test_receita_que_nao_lista_a_pasta_ganha_outra_rodada(runner, esperas, monkeypatch):
    """A listagem vem depois da coleta inteira: desistir na primeira queda jogaria fora quase uma hora de pedidos."""
    monkeypatch.setattr(cnpj, "atualizar_socios", lambda *_, **__: {})
    monkeypatch.setattr(cnpj, "basicos_da_carga", lambda *_: frozenset())
    runner.receita.falhas["listagem"] = [0, 502, 0]
    assert publicar.main(["cadastro"], ENSAIO) == 0 and esperas == [60]


def test_listagem_fora_do_contrato_nao_e_retomada(runner, esperas):
    runner.receita.falhas["listagem"] = [404]
    assert publicar.main(["cadastro"], ENSAIO) == coletar.SAIDA_ERRO and esperas == []


@pytest.fixture
def teto_do_catalogo(monkeypatch):
    """Troca o teto de uma fonte no catálogo, para todos os programas."""
    def trocar(dominio: str, teto: int) -> None:
        catalogo = coleta.carregar_catalogo()
        catalogo["fontes"][dominio]["teto"] = teto
        for modulo in (coleta, publicar):
            monkeypatch.setattr(modulo, "carregar_catalogo", lambda: copy.deepcopy(catalogo))
    return trocar


def _anotar_comandos(monkeypatch, modulo) -> list[list[str]]:
    """As listas de argumentos que o módulo recebe, sem mudar o que ele faz."""
    feitos, principal = [], modulo.main
    monkeypatch.setattr(modulo, "main", lambda argumentos: feitos.append(argumentos) or principal(argumentos))
    return feitos


@pytest.mark.parametrize("passo,modulo,fonte,falha,teto,na_primeira", [
    ("ipca", ipca, "ibge", {"status": [500] * 100}, 4, 3),
    ("anp", referencias, "anp", {"status": 500}, 4, 3),
    ("cadastro", cnpj, "receita", {"falhas": {"Empresas0.zip": [500] * 100}}, 20, 18)], ids=["ipca", "anp", "cadastro"])
def test_retomar_nao_rende_um_teto_novo_em_nenhuma_fonte(runner, esperas, monkeypatch, teto_do_catalogo, passo, modulo, fonte, falha, teto,
                                                         na_primeira):
    """A segunda rodada recebe só o que a primeira deixou, e a terceira nem começa."""
    fonte = getattr(runner, fonte)
    vars(fonte).update(falha)
    teto_do_catalogo(modulo.DOMINIO, teto)
    feitos = _anotar_comandos(monkeypatch, modulo)
    assert publicar.main([passo], {**ENSAIO, "INCLUIR_ANP": "true"}) == coletar.SAIDA_RETOMAVEL
    assert len(fonte.pedidos) == teto
    primeira, segunda = feitos
    assert "--teto" not in primeira and segunda == [*primeira, "--teto", str(teto - na_primeira)]


def test_rodada_seguinte_continua_o_arquivo_que_a_receita_cortou(runner, esperas):
    """Um byte por conexão: a primeira rodada para no limite de pedaços, e a segunda, no teto de 60. Nenhum byte é pedido de novo."""
    runner.receita.corte = 1
    assert publicar.main(["cadastro"], ENSAIO) == coletar.SAIDA_RETOMAVEL and esperas == [60]
    assert len(runner.receita.pedidos) == 60 and runner.receita.inicios == [("Empresas0.zip", i) for i in range(54)]


DO_DOWNLOAD, DOS_SOCIOS = 15, 10  # pedidos de cada programa do cadastro quando nada falha


@pytest.mark.parametrize("sobra,codigo", [(DOS_SOCIOS, 0), (4, coletar.SAIDA_RETOMAVEL)], ids=["cabe", "nao-cabe"])
def test_socios_recebem_so_o_que_o_download_deixou_do_teto(runner, esperas, monkeypatch, teto_do_catalogo, sobra, codigo):
    ambiente = {**ENSAIO, "CLASSES": "7510"}
    assert publicar.main(["coletar"], ambiente) == 0
    teto_do_catalogo(cnpj.DOMINIO, DO_DOWNLOAD + sobra)
    feitos = _anotar_comandos(monkeypatch, cnpj)
    assert publicar.main(["cadastro"], ambiente) == codigo and len(runner.receita.pedidos) == DO_DOWNLOAD + sobra
    assert [lista[0] for lista in feitos] == ["baixar", "atualizar-socios"] and esperas == []
    assert "--teto" not in feitos[0] and feitos[1][-2:] == ["--teto", str(sobra)]


def test_download_que_gasta_o_teto_inteiro_para_antes_dos_socios(runner, esperas, monkeypatch, teto_do_catalogo, capsys):
    teto_do_catalogo(cnpj.DOMINIO, DO_DOWNLOAD)
    feitos = _anotar_comandos(monkeypatch, cnpj)
    assert publicar.main(["cadastro"], ENSAIO) == coletar.SAIDA_RETOMAVEL
    assert [lista[0] for lista in feitos] == ["baixar"] and len(runner.receita.pedidos) == DO_DOWNLOAD and esperas == []
    assert f"{cnpj.DOMINIO}: o teto de {DO_DOWNLOAD} requisições" in capsys.readouterr().err


def test_teto_gasto_na_coleta_nao_para_os_passos_sem_rede(runner):
    ambiente = {**ENSAIO, "CLASSES": "7510", "SEM_CADASTRO": "true", "SEM_IPCA": "true", "TETO_REQUISICOES": "2"}
    for passo in ("coletar", "gerar", "preparar-release"):
        assert publicar.main([passo], ambiente) == 0, passo
    assert len(runner.compras.pedidos) == 2


def test_bloqueio_nao_e_retomado(runner, esperas):
    runner.compras.falhas[("classe-7510", 1)] = [429] * 100
    assert publicar.main(["coletar"], SEM_CADASTRO) == coletar.SAIDA_ERRO and esperas == [] and len(runner.compras.pedidos) == 3


def test_teto_menor_que_a_coleta_para_o_job_antes_da_geracao(runner, capsys):
    ambiente = {**ENSAIO, "CLASSES": "7510", "TETO_REQUISICOES": "1", "SEM_CADASTRO": "true"}
    assert publicar.main(["coletar"], ambiente) == coletar.SAIDA_RETOMAVEL
    assert "teto" in capsys.readouterr().err.lower() and len(runner.compras.pedidos) == 1


def test_historico_local_para_antes_da_rede_mesmo_sem_base(runner, capsys):
    from observatorio import retiradas
    retiradas.conferir(retiradas.Retiradas(registros=frozenset({31}), pedidos=1))
    for passo in ("ipca", "anp", "coletar"):
        assert publicar.main([passo], {**ENSAIO, "CLASSES": "7510"}) == coletar.SAIDA_ERRO
        assert "Falta pedido" in capsys.readouterr().err
    assert runner.compras.pedidos == runner.anp.pedidos == runner.ibge.pedidos == []
