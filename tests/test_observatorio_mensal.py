"""Rodada mensal: as entradas que ela descobre, a comparação que a interrompe, a conferência que deixa apagar a versão anterior e o
fluxo. Fontes falsas, sem nenhuma conexão."""
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from investigacao import coleta
from investigacao import m14_arquivos_do_cnpj as m14
from observatorio import acervo, cnpj, coletar, exportar, gerar, mensal, publicar
from tests import ficticio
from tests.test_observatorio_cnpj import MES, Receita, empresa, socio, zipado
from tests.test_observatorio_coletar import (ACOES, FLUXOS, MATERIAIS, MENSAL, Fonte, _bloco, _blocos_run, _jobs, _ler_fluxo, _passos,
                                             _sem_comentarios, rodar)
from tests.test_observatorio_publicar import PUBLICACAO, _rodar_o_job, _segredos_em, runner, sem_rede  # noqa: F401

AGORA = datetime(2027, 2, 16, 3, 0, tzinfo=timezone.utc)


# ---------- o mês do cadastro ----------

class Meses:
    """A raiz do cadastro com uma pasta por mês. Cada mês diz os arquivos que já chegaram."""

    def __init__(self, **faltando: set[str]):
        self.receitas = {mes: Receita(mes=mes) for mes in ("2026-10", "2026-11", "2026-12")}
        for mes, nomes in faltando.items():
            for nome in nomes:
                del self.receitas[mes.replace("_", "-").removeprefix("m")].arquivos[nome]
        self.raiz = m14.endereco_webdav(Receita.TOKEN, "/".join(m14.CAMINHO_CNPJ))
        self.listados: list[str] = []
        self.falhas: list[int] = []

    def __call__(self, url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        if metodo != "PROPFIND":
            return self.receitas[MES].transporte(url, cabecalhos, tempo_limite)
        self.listados.append(url.removeprefix(self.raiz).strip("/"))
        if self.falhas:
            return self.falhas.pop(0), {}, b""
        if url != self.raiz:
            return self.receitas[self.listados[-1]].transporte(url, cabecalhos, tempo_limite, metodo)
        caminho = urlsplit(self.raiz).path
        pasta = ("<d:response><d:href>{}</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>"
                 "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")
        return 207, {}, ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">' + pasta.format(caminho) + pasta.format(f"{caminho}temporario/")
                         + "".join(pasta.format(f"{caminho}{mes}/") for mes in self.receitas) + "</d:multistatus>").encode()

    def mes(self, pasta: Path, avisos=None) -> str:
        cliente = cnpj.novo_coletor(pasta, transporte=self, dormir=lambda segundos: None)
        return cnpj.mes_mais_novo(cliente, (avisos if avisos is not None else []).append)


def test_mes_do_cadastro_e_o_ultimo_publicado(tmp_path):
    meses = Meses()
    assert meses.mes(tmp_path / "m") == "2026-12" and meses.listados == ["", "2026-12"]


def test_mes_que_ainda_esta_chegando_fica_para_a_proxima(tmp_path):
    avisos = []
    assert Meses(m2026_12={"Socios9.zip", "Simples.zip"}).mes(tmp_path / "m", avisos) == "2026-11"
    assert avisos == ["O mês 2026-12 ainda não está inteiro na Receita: Simples, Socios"]


def test_dois_meses_incompletos_param_a_busca(tmp_path):
    """Recuar mais um mês usaria um cadastro velho sem ninguém saber."""
    with pytest.raises(cnpj.CadastroInvalido, match="dois últimos meses"):
        Meses(m2026_12={"Simples.zip"}, m2026_11={"Empresas0.zip"}).mes(tmp_path / "m")


def test_listagem_que_falha_nao_vira_mes_incompleto(tmp_path):
    meses = Meses()
    meses.falhas = [404]
    with pytest.raises(m14.ListagemInvalida) as erro:
        meses.mes(tmp_path / "m")
    assert not isinstance(erro.value, m14.ReceitaForaDoAr)  # 404 não melhora com espera
    assert meses.listados == [""]


# ---------- as entradas ----------

@pytest.fixture
def no_ar(tmp_path) -> Path:
    """O que o fluxo deixa na pasta: a tag da versão no ar, as que existem e o anexo com as classes."""
    pasta = tmp_path / "no-ar"
    pasta.mkdir()
    (pasta / "versao.txt").write_text("dados-2027-01-01-3\n", encoding="utf-8", newline="\n")
    (pasta / "tags.txt").write_text("refs/tags/dados-2027-01-01\nrefs/tags/dados-2027-01-01-3\n", encoding="utf-8", newline="\n")
    gravar_classes(pasta, {7930: {"1": 10}, 2610: {"2": 20}})
    return pasta


def gravar_classes(pasta: Path, classes: dict[int, dict[str, int]], retiradas: bool = False) -> None:
    (pasta / acervo.CLASSES).write_text(json.dumps({
        "versao": acervo.VERSAO, "retiradas": retiradas, "fornecedores_sem_nome": [],
        "classes": [{"classe": classe, "fonte": "f", "coleta_inicio": "2027-01-01T00:00:00Z", "coleta_fim": "2027-01-01T01:00:00Z",
                     "cadastro_do_cnpj": MES, "totais_por_pdm": totais, "totais_por_codigo": {}} for classe, totais in classes.items()]}),
        encoding="utf-8")


def test_entradas_saem_da_versao_que_esta_no_ar(no_ar):
    assert mensal.montar(no_ar, "2027-01", AGORA) == {
        "classes": "2610 7930", "mes_cnpj": "2027-01", "release_anterior": "dados-2027-01-01-3", "tag_release": "dados-2027-02-16"}


@pytest.mark.parametrize("existentes, tag", [((), "dados-2027-02-16"), (("dados-2027-02-16",), "dados-2027-02-16-2"),
                                             (("dados-2027-02-16", "dados-2027-02-16-2"), "dados-2027-02-16-3")])
def test_segunda_rodada_do_dia_ganha_numero(existentes, tag):
    assert mensal.tag_do_dia("2027-02-16", existentes) == tag


@pytest.mark.parametrize("nome, conteudo", [("versao.txt", "--repo=outro\n"), ("versao.txt", "dados-1\nclasses=1\n"), ("versao.txt", ""),
                                            (acervo.CLASSES, "{}"), (acervo.CLASSES, "não é json")])
def test_pasta_estranha_para_antes_da_rede_sem_mostrar_o_conteudo(no_ar, tmp_path, monkeypatch, capsys, nome, conteudo):
    monkeypatch.setattr(mensal, "_mes_com_espera", lambda: pytest.fail("foi à rede"))
    (no_ar / nome).write_text(conteudo, encoding="utf-8", newline="\n")
    assert mensal.main(["entradas", str(no_ar)], {"GITHUB_OUTPUT": str(tmp_path / "saida")}) == coletar.SAIDA_ERRO
    saida = capsys.readouterr()
    assert saida.out == "" and "Rodada mensal recusada" in saida.err and not (tmp_path / "saida").exists()
    assert not conteudo.strip() or conteudo.strip().splitlines()[0] not in saida.err


def test_versao_com_retiradas_ou_sem_classe_nao_serve(no_ar):
    gravar_classes(no_ar, {7930: {"1": 10}}, retiradas=True)
    with pytest.raises(mensal.EntradaInvalida, match="pedidos de retirada"):
        mensal.da_versao(no_ar)
    gravar_classes(no_ar, {})
    with pytest.raises(mensal.EntradaInvalida, match="nenhuma classe"):
        mensal.da_versao(no_ar)


@pytest.fixture
def receita_com_meses(tmp_path, monkeypatch):
    """O programa inteiro com a listagem falsa. Devolve a listagem e as esperas."""
    meses, esperas = Meses(), []
    monkeypatch.setattr(mensal, "CONTAGEM", tmp_path / "contagem")
    monkeypatch.setattr(coletar, "transporte_urllib", meses)
    monkeypatch.setattr(coletar.time, "sleep", esperas.append)
    return meses, esperas


def test_programa_acrescenta_as_entradas_a_saida_do_passo(no_ar, tmp_path, receita_com_meses, capsys):
    saida = tmp_path / "saida"
    saida.write_text("outra=1\n", encoding="utf-8", newline="\n")
    assert mensal.main(["entradas", str(no_ar)], {"GITHUB_OUTPUT": str(saida)}) == 0
    dia = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    linhas = saida.read_bytes().decode("utf-8").split("\n")
    assert linhas[:4] == ["outra=1", "classes=2610 7930", "mes_cnpj=2026-12", "release_anterior=dados-2027-01-01-3"]
    assert linhas[4].startswith(f"tag_release=dados-{dia[:7]}") and linhas[5:] == [""]
    assert json.loads(capsys.readouterr().out)["classes"] == "2610 7930"


def test_queda_de_rede_espera_e_tenta_de_novo(no_ar, receita_com_meses):
    meses, esperas = receita_com_meses
    meses.falhas = [0, 502, 0]  # as três tentativas de um pedido; 0 é a conexão que caiu
    assert mensal.main(["entradas", str(no_ar)], {}) == 0 and publicar.PAUSAS[0] in esperas and publicar.PAUSAS[1] not in esperas


def test_receita_fora_do_ar_para_depois_de_tres_buscas(no_ar, receita_com_meses, capsys):
    meses, esperas = receita_com_meses
    meses.falhas = [0] * 99
    assert mensal.main(["entradas", str(no_ar)], {}) == coletar.SAIDA_RETOMAVEL
    assert len(meses.listados) == 3 * coleta.MAX_TENTATIVAS_ERRO and [s for s in esperas if s in publicar.PAUSAS] == [*publicar.PAUSAS]
    assert "Rodada mensal recusada" in capsys.readouterr().err


# ---------- a comparação com a versão anterior ----------

@pytest.fixture
def coletada(tmp_path) -> Path:
    """58 registros na classe 7510 e 3 na 8110."""
    rodar(tmp_path / "coleta", Fonte(), classes=[7510, 8110])
    return tmp_path / "coleta"


def test_comparacao_conta_por_classe_e_deixa_a_nova_de_fora(coletada, tmp_path, capsys):
    gravar_classes(tmp_path, {7510: {"500": 57}, 9130: {"9": 1000}})  # a 8110 é nova, e a 9130 não foi pedida
    assert coletar.comparar(coletada, tmp_path) == {7510: {"antes": 57, "agora": 58}}
    assert coletar.main(["comparar", "--pasta", str(coletada), "--base-release", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"registros_por_classe": {"7510": {"antes": 57, "agora": 58}}}


@pytest.mark.parametrize("antes, passa", [(58, True), (61, True), (62, False), (1000, False)])
def test_queda_de_ate_cinco_por_cento_passa(coletada, tmp_path, antes, passa):
    """58 são 95,1% de 61 e 93,5% de 62."""
    gravar_classes(tmp_path, {7510: {"500": antes}})
    if passa:
        assert coletar.comparar(coletada, tmp_path)[7510] == {"antes": antes, "agora": 58}
    else:
        with pytest.raises(coletar.QuedaGrande, match=rf"7510, de {antes} para 58\. "):
            coletar.comparar(coletada, tmp_path)


def test_material_que_a_fonte_desativou_conta_como_queda(tmp_path):
    """O PDM some da lista da classe, e nenhuma consulta falha: só a comparação vê."""
    rodar(tmp_path / "coleta", Fonte(materiais=[{**m, "statusPdm": m["codigoPdm"] != 600} for m in MATERIAIS]), classes=[7510, 8110])
    gravar_classes(tmp_path, {7510: {"500": 58}, 8110: {"600": 3}})
    with pytest.raises(coletar.QuedaGrande, match=r"registros: 8110, de 3 para 0\. "):
        coletar.comparar(tmp_path / "coleta", tmp_path)


def test_coleta_pela_metade_nao_e_comparada(tmp_path):
    fonte = Fonte()
    fonte.falhas[("pdm-500", 1)] = [500] * coleta.MAX_TENTATIVAS_ERRO
    with pytest.raises(coletar.RespostaInesperada):
        rodar(tmp_path / "coleta", fonte, classes=[7510])
    gravar_classes(tmp_path, {7510: {"500": 1}})
    with pytest.raises(coletar.ColetaIncompleta):
        coletar.comparar(tmp_path / "coleta", tmp_path)


# ---------- a rodada, com as fontes falsas ----------

COMPLETA = {**PUBLICACAO, "CLASSES": "7510 8110", "TAG_RELEASE": "dados-2", "RELEASE_ANTERIOR": "dados-1"}


@pytest.fixture
def segunda(runner):  # noqa: F811
    """Uma primeira publicação com as duas classes, e o runner limpo para a seguinte."""
    _rodar_o_job({**PUBLICACAO, "CLASSES": "7510 8110"}, runner.pasta)
    (runner.pasta / "release").rename(runner.pasta / "release-anterior")
    for nome in ("coleta", "site", "cnpj"):
        shutil.rmtree(runner.pasta / nome)
    return runner


def _medidas(runner) -> dict:  # noqa: F811
    return json.loads((runner.pasta / "site-medidas.json").read_text(encoding="utf-8"))["versao_anterior"]


def test_rodada_completa_troca_todas_as_classes_e_mantem_o_historico(segunda, capsys):
    _rodar_o_job(COMPLETA, segunda.pasta)
    saida = capsys.readouterr()
    assert not _segredos_em(saida.out + saida.err)
    manifesto = json.loads((segunda.pasta / "site" / "dados" / "manifesto.json").read_text(encoding="utf-8"))
    assert {c["classe"]: c["origem"] for c in manifesto["classes"]} == {7510: "coleta", 8110: "coleta"}
    entradas = json.loads((segunda.pasta / "site" / "dados" / "novidades.json").read_text(encoding="utf-8"))["entradas"]
    assert len(entradas) == 2 and [c["classe"] for c in entradas[0]["classes_atualizadas"]] == [7510, 8110]
    assert entradas[0]["classes_mantidas"] == [] and _medidas(segunda)["nomes_so_dela"] == {"fornecedores": 0, "registros": 0}


def test_rodada_completa_conta_os_nomes_que_so_a_versao_anterior_mostra(segunda, capsys):
    """A indústria passou a ter um sócio só. Nenhuma classe foi mantida, então `perderam_o_nome` não vê."""
    receita = segunda.receita.arquivos
    receita["Empresas2.zip"] = zipado([empresa("22333444", "2062", "INDUSTRIA EXEMPLO LTDA")])
    receita["Socios2.zip"] = zipado([socio("22333444")])
    antes = [linha for linha in coletar.carregar_base(segunda.pasta / "release-anterior").linhas
             if linha["fornecedor_documento"] == ficticio.INDUSTRIA]
    capsys.readouterr()
    _rodar_o_job(COMPLETA, segunda.pasta)
    medidas = _medidas(segunda)
    assert antes and medidas["nomes_so_dela"] == {"fornecedores": 1, "registros": len(antes)}
    assert medidas["perderam_o_nome"] == {"fornecedores": 0, "registros": 0, "marcas": 0}
    saida = capsys.readouterr()
    assert "INDUSTRIA" not in (saida.out + saida.err).upper()


def test_classe_que_encolheu_para_antes_da_receita_ate_alguem_aceitar(segunda, capsys):
    segunda.compras.registros = segunda.compras.registros[:50]
    segunda.receita.pedidos.clear()
    capsys.readouterr()
    assert publicar.main(["coletar"], COMPLETA) == coletar.SAIDA_ERRO
    assert "queda de mais de 5%" in capsys.readouterr().err and segunda.receita.pedidos == []
    assert publicar.main(["coletar"], {**COMPLETA, "ACEITAR_QUEDA": "true"}) == 0


def test_sem_versao_anterior_nao_ha_o_que_comparar():
    assert [lista[0] for _, lista in publicar.comandos(publicar.conferir(PUBLICACAO))["coletar"]] == ["coletar"]
    assert [lista[0] for _, lista in publicar.comandos(publicar.conferir(COMPLETA))["coletar"]] == ["coletar", "comparar"]


def test_nome_que_aparece_em_outra_linha_nao_conta():
    class Anterior:
        linhas = [{"fornecedor_documento": documento} for documento in ("A", "A", "B", "C", None)]
    assert gerar.nomes_so_da_anterior([{"fornecedor_documento": "B"}, {"fornecedor_documento": None}], Anterior) == {
        "fornecedores": 2, "registros": 3}


# ---------- a versão anterior pode ser apagada? ----------

def _conferir(pasta: Path, anterior: str = "release-anterior", nova: str = "release") -> tuple[int, str | None]:
    """O passo do fluxo: a saída do programa e o que ele deixou para o passo que apaga."""
    saida = pasta / "saida"
    saida.unlink(missing_ok=True)
    codigo = mensal.main(["conferir-troca", str(pasta / anterior), str(pasta / nova)], {"GITHUB_OUTPUT": str(saida)})
    return codigo, saida.read_text(encoding="utf-8") if saida.exists() else None


def test_anterior_sai_quando_nenhuma_classe_encolheu(segunda, capsys):
    _rodar_o_job(COMPLETA, segunda.pasta)
    capsys.readouterr()
    assert mensal.encolheram(segunda.pasta / "release-anterior", segunda.pasta / "release") == {}
    assert _conferir(segunda.pasta) == (0, "apagar=true\n")
    assert "::" not in capsys.readouterr().out


def test_um_registro_a_menos_ja_mantem_a_anterior(segunda, capsys):
    """A queda passa no limite de 5% do Publicar, e a versão nova entra. A anterior fica."""
    sobra = next(r for r in segunda.compras.registros if r["codigoClasse"] == 7510)
    segunda.compras.registros = [r for r in segunda.compras.registros if r is not sobra]
    _rodar_o_job(COMPLETA, segunda.pasta)
    capsys.readouterr()
    (classe, conta), = mensal.encolheram(segunda.pasta / "release-anterior", segunda.pasta / "release").items()
    assert classe == 7510 and conta["agora"] == conta["antes"] - 1
    assert _conferir(segunda.pasta) == (0, "apagar=false\n")
    aviso = capsys.readouterr().out.splitlines()[0]
    assert aviso.startswith("::warning::") and aviso.endswith(f": 7510, de {conta['antes']} para {conta['agora']}")


def test_so_sai_a_versao_que_serviu_de_base(segunda, capsys):
    _rodar_o_job(COMPLETA, segunda.pasta)
    capsys.readouterr()
    for anterior, nova in (("release", "release"), ("release-anterior", "release-anterior"), ("release", "release-anterior")):
        assert _conferir(segunda.pasta, anterior, nova) == (coletar.SAIDA_ERRO, None)
        assert "não foi feita sobre esta anterior" in capsys.readouterr().err


def _estragar(pasta: Path, nome: str) -> None:
    (pasta / nome).write_bytes((pasta / nome).read_bytes() + b" ")


@pytest.mark.parametrize("estrago", [
    lambda pasta: _estragar(pasta / "release", next((pasta / "release").glob("classe-*.parquet")).name),
    lambda pasta: next((pasta / "release").glob("classe-*.parquet")).unlink(),
    lambda pasta: _estragar(pasta / "release", acervo.CLASSES),
    lambda pasta: _estragar(pasta / "release-anterior", acervo.CLASSES),
    lambda pasta: (pasta / "release-anterior" / acervo.CLASSES).unlink(),
    lambda pasta: _estragar(pasta / "release-anterior", coletar.INDICE),
    lambda pasta: (pasta / "release-anterior" / coletar.INDICE).unlink(),
    lambda pasta: shutil.rmtree(pasta / "release")],
    ids=["anexo mudado", "anexo faltando", "classes mudadas", "classes da anterior mudadas", "anterior sem classes",
         "índice da anterior mudado", "anterior sem índice", "sem a nova"])
def test_versao_estragada_para_sem_resposta(segunda, estrago):
    """Sem a saída, o passo que apaga não roda."""
    _rodar_o_job(COMPLETA, segunda.pasta)
    estrago(segunda.pasta)
    assert _conferir(segunda.pasta) == (coletar.SAIDA_ERRO, None)


@pytest.mark.parametrize("antes, agora, menores", [
    ({1: ({"10": 5}, {}), 2: ({"20": 7}, {})}, {1: ({"10": 5}, {})}, {2: {"antes": 7, "agora": 0}}),  # a classe sumiu
    ({1: ({"10": 5, "11": 3}, {})}, {1: ({"10": 8}, {}), 2: ({"20": 1}, {})}, {}),  # mudou de material, e a classe 2 é nova
    ({1: ({}, {"100": 4})}, {1: ({"10": 3}, {})}, {1: {"antes": 4, "agora": 3}}),  # a anterior só tinha a classe por código
    ({1: ({}, {"100": 4})}, {1: ({"10": 4}, {})}, {})])
def test_conta_de_cada_classe(tmp_path, monkeypatch, antes, agora, menores):
    pastas = {"anterior": antes, "nova": agora}
    for nome, classes in pastas.items():
        (tmp_path / nome).mkdir()
        gravar_classes(tmp_path / nome, {classe: pdms for classe, (pdms, _) in classes.items()})
        conteudo = json.loads((tmp_path / nome / acervo.CLASSES).read_text(encoding="utf-8"))
        for item in conteudo["classes"]:
            item["totais_por_codigo"] = classes[item["classe"]][1]
        (tmp_path / nome / acervo.CLASSES).write_text(json.dumps(conteudo), encoding="utf-8")
    indice = tmp_path / "anterior" / coletar.INDICE
    arquivo = tmp_path / "anterior" / acervo.CLASSES
    declarado = {"origem": f"acervo/{acervo.CLASSES}", "arquivo": acervo.CLASSES, "bytes": arquivo.stat().st_size, "sha256": exportar.sha256(arquivo)}
    indice.write_text(json.dumps({"arquivos": [declarado]}), encoding="utf-8")
    monkeypatch.setattr(coletar, "verificar_release", lambda pasta: {"versao_anterior": {"sha256": exportar.sha256(indice)}})
    assert mensal.encolheram(tmp_path / "anterior", tmp_path / "nova") == menores


# ---------- o fluxo ----------

@pytest.fixture(scope="module")
def jobs() -> dict[str, str]:
    return _jobs(_ler_fluxo(MENSAL))


def test_rodada_mensal_e_no_dia_18_e_a_manual_nasce_como_ensaio():
    texto = _sem_comentarios(_ler_fluxo(MENSAL))
    gatilhos = texto.split("\non:\n")[1].split("\npermissions:\n")[0]
    assert re.findall(r"^  (\S+):$", gatilhos, re.MULTILINE) == ["schedule", "workflow_dispatch"]
    assert gatilhos.startswith('  schedule:\n    - cron: "17 5 18 * *"\n  workflow_dispatch:\n') and gatilhos.count("cron:") == 1
    assert re.findall(r"^      (\S+):$", gatilhos, re.MULTILINE) == ["publicar"]
    assert _bloco(texto, "publicar", 6)["default"] == "false" and _bloco(texto, "publicar", 6)["type"] == "boolean"


def test_entradas_do_mensal_sao_as_que_o_publicar_recebe(jobs, no_ar):
    """Um nome errado chegaria vazio, e a rodada sairia sem versão anterior: o site perderia o histórico."""
    saidas = _bloco(jobs["entradas"], "outputs", 4)
    assert set(saidas) == set(mensal.montar(no_ar, MES, AGORA))
    assert saidas == {nome: f"${{{{ steps.montar.outputs.{nome} }}}}" for nome in saidas}
    publicacao = "${{ github.event_name == 'schedule' || inputs.publicar }}"
    passadas = _bloco(jobs["rodada"], "with", 4)
    assert passadas == {**{nome: f"${{{{ needs.entradas.outputs.{nome} }}}}" for nome in saidas}, "incluir_anp": "true",
                        "teto_requisicoes": '"1500"', "publicar_site": publicacao, "publicar_release": publicacao}
    aceitas = re.findall(r"^      (\w+):$", _ler_fluxo(MENSAL.with_name("publicar.yml")).split("\npermissions:\n")[0], re.MULTILINE)
    assert set(passadas) <= set(aceitas)
    assert publicar.conferir({**PUBLICACAO, "TETO_REQUISICOES": "1500"}).teto == 1500


def test_mensal_chama_o_publicar_do_mesmo_commit_depois_das_entradas(jobs):
    assert "    needs: entradas\n" in jobs["rodada"] and "    uses: ./.github/workflows/publicar.yml\n" in jobs["rodada"]
    assert set(jobs) == {"entradas", "rodada", "apagar_anterior"} and not re.search(r"^    (?:if|secrets):", jobs["rodada"], re.MULTILINE)


def test_permissoes_de_escrita_so_onde_o_publicar_precisa(jobs):
    assert _bloco(jobs["entradas"], "permissions", 4) == {"contents": "read"}
    assert _bloco(jobs["rodada"], "permissions", 4) == {"contents": "write", "pages": "write", "id-token": "write"}


def test_passos_das_entradas(jobs):
    passos = _passos(jobs["entradas"])
    ler, montar = passos[-2:]
    assert [i for i, passo in enumerate(passos) if "github.token" in passo] == [len(passos) - 2]
    assert _bloco(ler, "env", 8) == {"GH_TOKEN": "${{ github.token }}", "GH_REPO": "${{ github.repository }}"}
    assert "        id: montar\n" in montar and _blocos_run("      - " + montar) == ["python -m observatorio.mensal entradas build/no-ar"]
    comando, = _blocos_run("      - " + ler)
    assert re.findall(r"\bgh +(\w+ [\w-]+)", comando) == ["release view", "release download", "api --paginate"]
    assert all(f"build/no-ar/{nome}" in comando for nome in ("versao.txt", "tags.txt")) and f"--pattern {acervo.CLASSES}" in comando
    assert set(re.findall(r"uses: (\S+)@", jobs["entradas"])) <= set(ACOES)


def test_anterior_so_e_apagada_depois_de_tudo_publicado_e_conferido(jobs):
    """`needs` só deixa o job rodar se o site e a versão nova foram ao ar; o `if` o tira do ensaio; a saída da conferência, do aviso."""
    job = jobs["apagar_anterior"]
    assert "    needs: [entradas, rodada]\n    if: github.event_name == 'schedule' || inputs.publicar\n" in job
    assert _bloco(job, "permissions", 4) == {"contents": "write"} and set(re.findall(r"uses: (\S+)@", job)) <= set(ACOES)
    baixar, conferir, apagar = passos = _passos(job)[-3:]
    token = {"GH_TOKEN": "${{ github.token }}", "GH_REPO": "${{ github.repository }}"}
    anterior, nova = ("${{ needs.entradas.outputs." + nome + " }}" for nome in ("release_anterior", "tag_release"))
    assert _bloco(baixar, "env", 8) == {**token, "ANTERIOR": anterior, "NOVA": nova}
    assert _bloco(apagar, "env", 8) == {**token, "ANTERIOR": anterior}
    assert [i for i, passo in enumerate(_passos(job)) if "github.token" in passo] == [len(_passos(job)) - 3, len(_passos(job)) - 1]
    assert [_blocos_run("      - " + passo) for passo in passos] == [
        [f'gh release download "$NOVA" --dir build/nova\ngh release download "$ANTERIOR" --pattern {coletar.INDICE} '
         f'--pattern {acervo.CLASSES} --dir build/anterior'],
        ["python -m observatorio.mensal conferir-troca build/anterior build/nova"], ['gh release delete "$ANTERIOR" --yes']]
    assert "        id: conferir\n" in conferir and "        if: steps.conferir.outputs.apagar == 'true'\n" in apagar


def test_so_a_rodada_mensal_apaga_versao_e_num_passo_so():
    fluxos = {caminho.name: _sem_comentarios(_ler_fluxo(caminho)) for caminho in FLUXOS}
    assert {nome: texto.count("gh release delete") for nome, texto in fluxos.items() if "delete" in texto} == {"mensal.yml": 1}
