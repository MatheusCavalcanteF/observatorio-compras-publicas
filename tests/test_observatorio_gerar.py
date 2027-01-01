"""A pasta de saída da geração: o que pode ser trocado e o que é recusado sem tocar em nada. Sem rede."""
import hashlib
import json
import os
import shutil
import socket
from pathlib import Path

import pytest

from observatorio import coletar, exportar, fornecedores, gerar, ipca, referencias, retiradas, site
from tests import ficticio
from tests.ficticio import registro

DA_ANP = {"semanal.xlsx": {"url": "https://exemplo.org/semanal.xlsx", "bytes": 10, "sha256": "0" * 64, "coletado_em": "2026-12-01T00:00:00Z"}}


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


@pytest.fixture(scope="module")
def modelo(tmp_path_factory) -> Path:
    pasta = tmp_path_factory.mktemp("modelo") / "site"
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), pasta)
    return pasta


@pytest.fixture
def pronto(modelo, tmp_path) -> Path:
    """Um site gerado, numa pasta que o teste pode estragar."""
    return Path(shutil.copytree(modelo, tmp_path / "site"))


@pytest.fixture
def sem_tratar(monkeypatch):
    """A recusa vem antes de ler as entradas e de começar o tratamento."""
    def recusar(*_, **__):
        pytest.fail("começou a geração antes de conferir a saída")
    for modulo, nome in ((gerar, "entrada"), (gerar, "tratar"), (ipca, "carregar"), (referencias, "carregar_anp"), (retiradas, "carregar")):
        monkeypatch.setattr(modulo, nome, recusar)


def retrato(pasta: Path) -> dict[str, str | None]:
    """Tudo o que há na pasta, com o SHA-256 dos arquivos. Sobra de uma troca pela metade também aparece."""
    return {caminho.relative_to(pasta).as_posix(): hashlib.sha256(caminho.read_bytes()).hexdigest() if caminho.is_file() else None
            for caminho in sorted(pasta.rglob("*"))}


def gravar(caminho: Path, conteudo) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(conteudo if isinstance(conteudo, str) else json.dumps(conteudo), encoding="utf-8", newline="\n")


def recusada(saida: Path, motivo: str, *entradas: Path) -> None:
    with pytest.raises(gerar.SaidaOcupada, match=motivo):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida, entradas=entradas)


# ---------- troca legítima ----------

def test_topo_do_site_e_o_que_a_troca_conhece(modelo):
    """Página nova em site.py precisa entrar em NO_TOPO, senão a segunda geração na mesma pasta é recusada."""
    estaticos = {estatico.name for estatico in site.ESTATICOS.iterdir()}
    arquivos = {caminho.name for caminho in modelo.iterdir() if caminho.is_file()}
    subpastas = {caminho.name for caminho in modelo.iterdir() if caminho.is_dir()}
    assert arquivos == gerar.ARQUIVOS_NO_TOPO | estaticos  # os de ARQUIVOS_COM_ENDERECO só saem com o endereço do site
    assert subpastas == gerar.SUBPASTAS_NO_TOPO
    assert arquivos | subpastas == gerar.NO_TOPO | estaticos


def test_site_completo_com_ipca_anp_e_combinacoes_divididas_e_substituido(tmp_path):
    """Um site com todas as opções ativas continua sendo reconhecido e trocado na geração seguinte."""
    combustivel = [registro(200 + i, codigoItemCatalogo=461506, descricaoItem="GASOLINA COMUM", codigoPdm=700,
                            nomePdm="GASOLINA", codigoClasse=9130, nomeClasse="COMBUSTIVEIS",
                            dataCompra="2026-02-15", precoUnitario=6.1 + i * 0.05, siglaUnidadeFornecimento="L",
                            capacidadeUnidadeFornecimento=0.0, siglaUnidadeMedida=None) for i in range(6)]
    extras = [registro(300 + i, codigoItemCatalogo=1000 + i, descricaoItem=f"ITEM {i}", codigoPdm=500,
                       nomePdm="MATERIAL DE EXEMPLO", codigoClasse=7510, nomeClasse="ARTIGOS DE EXEMPLO")
              for i in range(site.DETALHES_NA_PAGINA + 2)]
    completa = exportar.Carga([ficticio.registros(), combustivel, extras], "2026-11-13T04:06:22Z", "2026-11-13T04:14:12Z")
    meses = [f"2025-{m:02d}" for m in range(7, 13)] + [f"2026-{m:02d}" for m in range(1, 7)]
    serie = ipca.montar({mes: 7000.0 + i * 10.0 for i, mes in enumerate(meses)}, procedencia={
        "versao": ipca.VERSAO, "fonte": ipca.FONTE, "endereco": ipca.ENDERECO, "agregado": ipca.AGREGADO,
        "variavel": ipca.VARIAVEL, "base": ipca.BASE, "coletado_em": "2026-12-01T00:00:00Z", "sha256": "0" * 64})
    anp = referencias.montar_anp(
        [referencias.ResumoDaAnp("2026-02", "PA", "GASOLINA", referencias.LITRO, 6.0, 5.8, 6.2, 5.5, 6.5, 10, 5)],
        [{"arquivo": "semanal.csv", "url": f"{referencias.GOV}/semanal.csv", "bytes": 100, "sha256": "a" * 64,
          "coletado_em": "2026-12-01T00:00:00Z"}])
    pasta = tmp_path / "site"
    medidas = gerar.gerar(completa, ficticio.cadastro(), pasta, serie=serie, anp=anp)
    assert (pasta / "dados" / "ipca.json").is_file()
    assert (pasta / "dados" / "anp.json").is_file()
    assert any((pasta / "orgao").glob("*.html"))
    assert any((pasta / "fornecedor").glob("*.html"))
    assert any((pasta / "material").glob("500-*.html"))

    antes = retrato(pasta)
    so_um = exportar.Carga([[registro(1)]], "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z")
    assert gerar.gerar(so_um, fornecedores.SEM_CADASTRO, pasta)["registros"] == 1
    assert not (pasta / "fornecedor").exists()
    assert retrato(pasta) != antes and [caminho.name for caminho in tmp_path.iterdir()] == ["site"]

    # Sem a pasta `fornecedor/`, a geração seguinte continua substituindo normalmente.
    assert gerar.gerar(completa, ficticio.cadastro(), pasta, serie=serie, anp=anp)["registros"] == medidas["registros"]
    assert (pasta / "fornecedor").is_dir() and [caminho.name for caminho in tmp_path.iterdir()] == ["site"]


def test_geracao_anterior_e_trocada_e_a_falha_no_meio_a_preserva(pronto, tmp_path, monkeypatch):
    so_um = exportar.Carga([[registro(1)]], "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z")
    antes = retrato(pronto)
    assert gerar.gerar(so_um, ficticio.cadastro(), pronto)["registros"] == 1
    trocado = retrato(pronto)
    assert trocado != antes and [caminho.name for caminho in tmp_path.iterdir()] == ["site"]

    def falhar(*_, **__):
        raise RuntimeError("interrupção")
    monkeypatch.setattr(site, "gerar_site", falhar)
    with pytest.raises(RuntimeError, match="interrupção"):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), pronto)
    assert retrato(pronto) == trocado and [caminho.name for caminho in tmp_path.iterdir()] == ["site"]


def test_site_de_antes_com_um_json_por_orgao_ainda_pode_ser_trocado(tmp_path):
    """Até janeiro de 2027 as fichas iam para `dados/` e para o manifesto. Gerar por cima de um site desses leva os arquivos embora."""
    pasta = tmp_path / "site"
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), pasta)
    antigo, caminho = pasta / "dados" / "orgao" / "100001.json", pasta / "dados" / "manifesto.json"
    antigo.parent.mkdir()
    antigo.write_text("{}", encoding="utf-8")
    manifesto = json.loads(caminho.read_text(encoding="utf-8"))
    manifesto["arquivos"].append({"arquivo": "dados/orgao/100001.json", "bytes": 2, "sha256": exportar.sha256(antigo)})
    caminho.write_text(json.dumps(manifesto), encoding="utf-8")
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), pasta)
    assert (pasta / "index.html").is_file() and not antigo.parent.exists() and [a.name for a in tmp_path.iterdir()] == ["site"]


def test_pasta_vazia_e_caminho_relativo_servem(tmp_path, monkeypatch):
    (tmp_path / "vazia").mkdir()
    monkeypatch.chdir(tmp_path)
    for saida in (Path("vazia"), Path("nova"), Path("vazia") / ".." / "outra"):
        assert gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida)["registros"] > 0
    assert sorted(caminho.name for caminho in tmp_path.iterdir()) == ["nova", "outra", "vazia"]


def test_linha_de_comando_troca_a_geracao_anterior_com_a_entrada_ao_lado(pronto, tmp_path, monkeypatch, capsys):
    vistas = []
    original = gerar.gerar
    monkeypatch.setattr(gerar, "entrada", lambda *_: (ficticio.carga(), ficticio.cadastro(), None))
    monkeypatch.setattr(gerar, "gerar", lambda *args: vistas.append(args[-1]) or original(*args))
    (tmp_path / "coleta").mkdir()
    assert gerar.main(["--coleta", str(tmp_path / "coleta"), "--saida", str(pronto)]) == 0
    assert vistas == [[tmp_path / "coleta"]]
    assert sorted(caminho.name for caminho in tmp_path.iterdir()) == ["coleta", "site", "site-medidas.json"]


def test_linha_de_comando_aceita_responsavel_e_recusa_invalido(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gerar, "entrada", lambda *_: (ficticio.carga(), ficticio.cadastro(), None))
    saida = tmp_path / "site"
    assert gerar.main(["--saida", str(saida), "--responsavel", "Projeto Exemplo (contato)"]) == 0
    html = (saida / "metodologia.html").read_text(encoding="utf-8")
    assert "<p>Este site é mantido por Projeto Exemplo (contato).</p>" in html[html.index('<h2 id="reportar">'):]


@pytest.mark.parametrize("valor", ["   ", "linha1\nlinha2", "com\ttab", "a\x00b", "x" * 201])
def test_linha_de_comando_recusa_responsavel_invalido_antes_de_ler_entradas(tmp_path, sem_tratar, capsys, valor):
    with pytest.raises(SystemExit) as saida:
        gerar.main(["--saida", str(tmp_path / "site"), "--responsavel", valor])
    assert saida.value.code == 2
    assert not (tmp_path / "site").exists()


# ---------- pasta que não é só um site gerado ----------

def test_raiz_do_repositorio_com_o_manifesto_da_anp_nao_e_apagada(tmp_path, monkeypatch, sem_tratar):
    """`baixar-anp --pasta dados` deixa um dados/manifesto.json na raiz, e ele não faz do repositório um site."""
    repositorio = tmp_path / "repositorio"
    gravar(repositorio / "dados" / "manifesto.json", DA_ANP)
    gravar(repositorio / "observatorio" / "gerar.py", "codigo")
    antes = retrato(tmp_path)
    recusada(repositorio, "geração anterior")  # um clone qualquer, sem ser o repositório em uso
    monkeypatch.setattr(coletar, "RAIZ", repositorio)
    monkeypatch.chdir(repositorio)
    for saida in (repositorio, Path("."), repositorio / "dados", tmp_path):
        recusada(saida, "repositório")
        with pytest.raises(gerar.SaidaOcupada, match="repositório"):
            gerar.main(["--saida", str(saida)])
    assert retrato(tmp_path) == antes


def test_repositorio_e_recusado_mesmo_com_cara_de_site(pronto, tmp_path, monkeypatch, sem_tratar):
    antes = retrato(tmp_path)
    monkeypatch.setattr(coletar, "RAIZ", pronto)
    recusada(pronto, "repositório")
    monkeypatch.setattr(coletar, "RAIZ", pronto / "material")
    recusada(pronto, "repositório")
    assert retrato(tmp_path) == antes


def test_repositorio_em_uso_e_recusado():
    for pasta in (coletar.RAIZ, coletar.RAIZ / "dados", coletar.RAIZ.parent):
        with pytest.raises(gerar.SaidaOcupada, match="repositório"):
            coletar.conferir_destino(pasta, gerar.SaidaOcupada)


@pytest.mark.parametrize("extra", [
    "notas.txt", "CNAME", ".git/config", "observatorio/gerar.py", "coleta/estado.json",
    "dados/notas.txt", "dados/pdm/extra.json", "dados/coleta/estado.json",
    "material/rascunho.txt", "material/extra/arquivo.html",
    "orgao/rascunho.txt", "orgao/extra/arquivo.html",
    "fornecedor/rascunho.txt", "fornecedor/extra/arquivo.html",
])
def test_site_com_outra_coisa_ao_lado_e_recusado(pronto, tmp_path, sem_tratar, extra):
    gravar(pronto / extra, "importante")
    antes = retrato(tmp_path)
    recusada(pronto, "geração anterior")
    assert retrato(tmp_path) == antes and (pronto / extra).read_text(encoding="utf-8") == "importante"


@pytest.mark.parametrize("subpasta", ["dados/extra", "material/extra", "orgao/extra", "fornecedor/extra"])
def test_subpasta_extra_vazia_dentro_do_site_e_recusada(pronto, tmp_path, sem_tratar, subpasta):
    (pronto / subpasta).mkdir(parents=True)
    antes = retrato(tmp_path)
    recusada(pronto, "geração anterior")
    assert retrato(tmp_path) == antes and (pronto / subpasta).is_dir()


@pytest.mark.parametrize("arquivo_topo", ["index.html", "estilo.css"])
def test_pasta_no_lugar_de_arquivo_do_topo_e_recusada(pronto, tmp_path, sem_tratar, arquivo_topo):
    (pronto / arquivo_topo).unlink()
    gravar(pronto / arquivo_topo / "arquivo.txt", "importante")
    antes = retrato(tmp_path)
    recusada(pronto, "geração anterior")
    assert retrato(tmp_path) == antes and (pronto / arquivo_topo / "arquivo.txt").read_text(encoding="utf-8") == "importante"


@pytest.mark.parametrize("subpasta_topo", ["material", "orgao", "fornecedor", "dados"])
def test_arquivo_no_lugar_de_subpasta_do_topo_e_recusado(pronto, tmp_path, sem_tratar, subpasta_topo):
    shutil.rmtree(pronto / subpasta_topo)
    gravar(pronto / subpasta_topo, "importante")
    antes = retrato(tmp_path)
    recusada(pronto, "geração anterior")
    assert retrato(tmp_path) == antes and (pronto / subpasta_topo).read_text(encoding="utf-8") == "importante"


def test_so_arquivo_do_topo_sem_dados_e_recusado(tmp_path, sem_tratar):
    pasta = tmp_path / "site"
    gravar(pasta / "index.html", "importante")
    antes = retrato(tmp_path)
    recusada(pasta, "geração anterior")
    assert retrato(tmp_path) == antes and (pasta / "index.html").read_text(encoding="utf-8") == "importante"


def test_manifesto_sozinho_ou_sem_arquivo_declarado_e_recusado(pronto, tmp_path, sem_tratar):
    so_manifesto = tmp_path / "so-manifesto"
    gravar(so_manifesto / "dados" / "manifesto.json", (pronto / "dados" / "manifesto.json").read_text(encoding="utf-8"))
    antes_so = retrato(so_manifesto)
    recusada(so_manifesto, "geração anterior")
    assert retrato(so_manifesto) == antes_so

    (pronto / "dados" / "indice.json").unlink()
    antes = retrato(pronto)
    recusada(pronto, "geração anterior")
    assert retrato(pronto) == antes

    gravar(pronto / "dados" / "indice.json" / "arquivo.txt", "importante")
    antes_pasta = retrato(pronto)
    recusada(pronto, "geração anterior")
    assert retrato(pronto) == antes_pasta and (pronto / "dados" / "indice.json" / "arquivo.txt").read_text(encoding="utf-8") == "importante"


def _manifesto_com(**campos):
    return lambda manifesto: {**manifesto, **campos}


@pytest.mark.parametrize("estrago", [
    lambda manifesto: DA_ANP, lambda manifesto: {}, lambda manifesto: [manifesto], lambda manifesto: "{", lambda manifesto: "",
    *(lambda manifesto, campo=campo: {c: v for c, v in manifesto.items() if c != campo}
      for campo in ("versao", "fonte", "coleta_inicio", "coleta_fim", "registros", "arquivos")),
    _manifesto_com(versao=True), _manifesto_com(registros="61"), _manifesto_com(fonte=None), _manifesto_com(arquivos=[]),
    _manifesto_com(arquivos={"a": 1}), _manifesto_com(arquivos=["dados/indice.json"]),
    _manifesto_com(arquivos=[{"arquivo": "dados/indice.json"}]), _manifesto_com(arquivos=[{"sha256": "0" * 64}]),
    _manifesto_com(arquivos=[{"arquivo": "dados/indice.json", "sha256": "curto"}]),
    _manifesto_com(arquivos=[{"arquivo": "dados/../fora.txt", "sha256": "0" * 64}]),
    _manifesto_com(arquivos=[{"arquivo": "dados/./indice.json", "sha256": "0" * 64}]),
    _manifesto_com(arquivos=[{"arquivo": "dados\\indice.json", "sha256": "0" * 64}]),
    _manifesto_com(arquivos=[{"arquivo": "dados/manifesto.json", "sha256": "0" * 64}]),
    lambda manifesto: {**manifesto, "arquivos": [*manifesto["arquivos"], manifesto["arquivos"][0]]},
])
def test_manifesto_que_nao_e_de_um_site_e_recusado(pronto, tmp_path, sem_tratar, estrago):
    caminho = pronto / "dados" / "manifesto.json"
    gravar(caminho, estrago(json.loads(caminho.read_text(encoding="utf-8"))))
    antes = retrato(tmp_path)
    recusada(pronto, "geração anterior")
    assert retrato(tmp_path) == antes


def test_sem_manifesto_ou_com_uma_pasta_no_lugar_dele_e_recusado(pronto, tmp_path, sem_tratar):
    (pronto / "dados" / "manifesto.json").unlink()
    recusada(pronto, "geração anterior")
    (pronto / "dados" / "manifesto.json").mkdir()
    recusada(pronto, "geração anterior")
    assert (pronto / "index.html").is_file() and [caminho.name for caminho in tmp_path.iterdir()] == ["site"]


def test_manifesto_atras_de_um_link_nao_vale(pronto, tmp_path, sem_tratar, fazer_link):
    (pronto / "dados").rename(tmp_path / "dados-de-verdade")
    fazer_link(pronto / "dados", tmp_path / "dados-de-verdade")
    antes = retrato(tmp_path)
    recusada(pronto, "geração anterior")
    assert retrato(tmp_path) == antes


@pytest.mark.parametrize("troca", [
    "arquivo_em_dados", "subpasta_em_dados", "extra_em_dados",
    "arquivo_no_topo", "subpasta_no_topo", "arquivo_em_material",
])
def test_link_dentro_do_site_e_recusado_sem_tocar_no_alvo(pronto, tmp_path, sem_tratar, fazer_link, troca):
    alvo = tmp_path / "alvo"
    if troca == "arquivo_em_dados":
        gravar(alvo, (pronto / "dados" / "indice.json").read_text(encoding="utf-8"))
        (pronto / "dados" / "indice.json").unlink()
        fazer_link(pronto / "dados" / "indice.json", alvo)
    elif troca == "subpasta_em_dados":
        (pronto / "dados" / "pdm").rename(alvo)
        fazer_link(pronto / "dados" / "pdm", alvo)
    elif troca == "extra_em_dados":
        gravar(alvo / "segredo.txt", "importante")
        fazer_link(pronto / "dados" / "atalho", alvo)
    elif troca == "arquivo_no_topo":
        gravar(alvo, (pronto / "index.html").read_text(encoding="utf-8"))
        (pronto / "index.html").unlink()
        fazer_link(pronto / "index.html", alvo)
    elif troca == "subpasta_no_topo":
        (pronto / "material").rename(alvo)
        fazer_link(pronto / "material", alvo)
    else:
        gravar(alvo, "<html>protegido</html>")
        fazer_link(pronto / "material" / "atalho.html", alvo)
    antes = retrato(tmp_path)
    recusada(pronto, "geração anterior")
    assert retrato(tmp_path) == antes


@pytest.mark.parametrize("troca", ["subpasta_em_dados", "extra_em_dados", "subpasta_no_topo"])
def test_juncao_dentro_do_site_e_recusada_sem_tocar_no_alvo(pronto, tmp_path, sem_tratar, fazer_juncao, troca):
    alvo = tmp_path / "alvo"
    if troca == "subpasta_em_dados":
        (pronto / "dados" / "pdm").rename(alvo)
        link = pronto / "dados" / "pdm"
    elif troca == "extra_em_dados":
        gravar(alvo / "segredo.txt", "importante")
        link = pronto / "dados" / "atalho"
    else:
        (pronto / "material").rename(alvo)
        link = pronto / "material"
    fazer_juncao(link, alvo)
    antes = retrato(tmp_path)
    recusada(pronto, "geração anterior")
    assert retrato(tmp_path) == antes and link.is_junction()


def test_arquivo_no_lugar_da_pasta_e_recusado(tmp_path, sem_tratar):
    gravar(tmp_path / "site", "importante")
    recusada(tmp_path / "site", "geração anterior")
    assert (tmp_path / "site").read_text(encoding="utf-8") == "importante"


# ---------- entradas ----------

OPCOES = ("--coleta", "--cnpj", "--base-release", "--retiradas", "--ipca", "--anp")
DE_PASTA = OPCOES[:3]


def _recusada_nas_duas_portas(saida: Path, opcao: str, entrada: Path) -> None:
    recusada(saida, "entradas", entrada)
    with pytest.raises(gerar.SaidaOcupada, match="entradas"):
        gerar.main([opcao, str(entrada), "--saida", str(saida)])


@pytest.mark.parametrize("opcao", OPCOES)
def test_saida_que_e_ou_contem_uma_entrada_e_recusada(pronto, tmp_path, sem_tratar, opcao):
    """A pasta é um site válido, que poderia ser trocado se a entrada não estivesse nela."""
    entrada = pronto / "dados" / "entrada"
    if opcao in DE_PASTA:
        gravar(entrada / "estado.json", {})
    else:
        gravar(entrada, {})
    antes = retrato(tmp_path)
    _recusada_nas_duas_portas(pronto, opcao, entrada)
    _recusada_nas_duas_portas(entrada, opcao, entrada)
    _recusada_nas_duas_portas(pronto, opcao, pronto)
    assert retrato(tmp_path) == antes


@pytest.mark.parametrize("opcao", DE_PASTA)
def test_saida_dentro_de_uma_pasta_de_entrada_e_recusada(tmp_path, monkeypatch, sem_tratar, opcao):
    entrada = tmp_path / "entrada"
    gravar(entrada / "estado.json", {})
    antes = retrato(tmp_path)
    monkeypatch.chdir(tmp_path)
    for saida in (entrada / "site", entrada / "a" / "b", Path("entrada") / "site", tmp_path / "x" / ".." / "entrada" / "site"):
        _recusada_nas_duas_portas(saida, opcao, entrada)
    assert retrato(tmp_path) == antes


def test_cada_entrada_e_conferida_quando_ha_varias(pronto, tmp_path, sem_tratar):
    for posicao in range(len(OPCOES)):
        argumentos = [parte for i, opcao in enumerate(OPCOES)
                      for parte in (opcao, str(pronto / "dados" if i == posicao else tmp_path / f"entrada{i}"))]
        with pytest.raises(gerar.SaidaOcupada, match="entradas"):
            gerar.main([*argumentos, "--saida", str(pronto)])


# ---------- links, raiz do disco e pasta atual ----------

@pytest.mark.parametrize("alvo", ["vazia", "site", "arquivo", "ausente"])
def test_link_na_saida_e_recusado(pronto, tmp_path, sem_tratar, fazer_link, alvo):
    (tmp_path / "vazia").mkdir()
    gravar(tmp_path / "arquivo", "importante")
    fazer_link(tmp_path / "link", tmp_path / alvo)
    antes = retrato(tmp_path)
    recusada(tmp_path / "link", "link")
    with pytest.raises(gerar.SaidaOcupada, match="link"):
        gerar.main(["--saida", str(tmp_path / "link")])
    assert retrato(tmp_path) == antes


@pytest.mark.parametrize("alvo", ["vazia", "site"])
def test_juncao_na_saida_e_recusada(pronto, tmp_path, sem_tratar, fazer_juncao, alvo):
    (tmp_path / "vazia").mkdir()
    fazer_juncao(tmp_path / "link", tmp_path / alvo)
    antes = retrato(tmp_path)
    recusada(tmp_path / "link", "link")
    with pytest.raises(gerar.SaidaOcupada, match="link"):
        gerar.main(["--saida", str(tmp_path / "link")])
    assert retrato(tmp_path) == antes and (tmp_path / "link").is_junction()


def test_raiz_do_disco_e_recusada(tmp_path, monkeypatch, sem_tratar):
    raiz = Path(tmp_path.anchor)
    recusada(raiz, "raiz do disco")
    with pytest.raises(gerar.SaidaOcupada, match="raiz do disco"):
        gerar.main(["--saida", str(raiz)])
    monkeypatch.chdir(raiz)
    recusada(Path("."), "raiz do disco")


def test_pasta_atual_com_outros_arquivos_e_recusada(tmp_path, monkeypatch, sem_tratar):
    gravar(tmp_path / "notas.txt", "importante")
    monkeypatch.chdir(tmp_path)
    recusada(Path("."), "geração anterior")
    assert retrato(tmp_path).keys() == {"notas.txt"}


def test_pasta_atual_com_uma_geracao_anterior(pronto, tmp_path, monkeypatch):
    """O Windows não deixa mover a pasta atual de um processo. A troca falha, e a geração anterior fica inteira."""
    antes = retrato(pronto)
    so_um = exportar.Carga([[registro(1)]], "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z")
    monkeypatch.chdir(pronto)
    if os.name == "nt":
        with pytest.raises(PermissionError):
            gerar.gerar(so_um, ficticio.cadastro(), Path("."))
        assert retrato(pronto) == antes
    else:
        assert gerar.gerar(so_um, ficticio.cadastro(), Path("."))["registros"] == 1
        assert retrato(pronto) != antes
    assert [caminho.name for caminho in tmp_path.iterdir()] == ["site"]
