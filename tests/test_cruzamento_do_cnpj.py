"""Testes da medição 15 que não usam rede nem os arquivos da Receita. CNPJs, nomes e naturezas fictícios."""
import hashlib
import io
import itertools
import json
import zipfile

import pytest

from investigacao import cadastro_cnpj as cad
from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import privacidade as p
from investigacao.documento import digitos_verificadores_cnpj


def cnpj(base12: str) -> str:
    return base12 + digitos_verificadores_cnpj(base12)


NATUREZAS = [None, "2135", "2062", "2240", "2305", "4120", "0000", "8885", "9999", "2054", "1031"]
QUADROS = [None, (0, "nenhum"), (1, "1"), (1, "2"), (1, "3"), (1, "misto"), (2, "2"), (3, "misto"),
           (1, "indeterminado"), (0, "indeterminado"), (2, "indeterminado")]


@pytest.mark.parametrize("natureza,mei,socios", list(itertools.product(NATUREZAS, [False, True], QUADROS)))
def test_motivo_concorda_com_a_regra_de_mascaramento(natureza, mei, socios):
    cadastro = p.Cadastro(natureza=natureza, mei=mei, socios=socios)
    classe, porque = m15.motivo(cadastro)
    assert classe == p.classificar_fornecedor(cnpj("112223330001"), cadastro=cadastro)
    assert porque


def _fornecedor(natureza, nome, linhas=1):
    return {"registros": {(natureza, nome)}, "naturezas": {natureza}, "linhas": linhas, "tipos": {"PJ"}}


def _amostra():
    return {"linhas": 12, "fornecedores": {
        # Limitada de um sócio pessoa física: o cadastro mascara.
        cnpj("112223330001"): _fornecedor("2062", "MERCADO EXEMPLO LTDA", 3),
        cnpj("112223330002"): _fornecedor("2062", "MERCADO EXEMPLO LTDA"),
        # MEI pelo cadastro, com razão social de firma individual.
        cnpj("445556660001"): _fornecedor("2135", "44.555.666 FULANA DE EXEMPLO", 2),
        # Sociedade anônima; a natureza mudou de 2054 para 2046, nenhum sinal: aparece.
        cnpj("778889990001"): _fornecedor("2054", "EXEMPLO S.A."),
        # Fora da base.
        cnpj("12ABC3450001"): _fornecedor(None, "EXEMPLO ALFA LTDA"),
        # O cadastro exibiria (limitada de dois sócios); natureza 2135 e razão social de firma individual na compra.
        cnpj("556667770001"): _fornecedor("2135", "FULANA DE EXEMPLO 12345678901", 2),
        # O cadastro exibiria (limitada de três sócios); só a razão social é de firma individual.
        cnpj("998887770001"): _fornecedor("2062", "BELTRANO DE EXEMPLO 98765432100"),
        # O cadastro exibiria (S.A.); só a natureza informada na compra é de uma pessoa só.
        cnpj("665554440001"): _fornecedor("2305", "OFICINA EXEMPLO"),
        # CNPJ básico repetido em Empresas: sem confirmação, mesmo sendo S.A.
        cnpj("334445550001"): _fornecedor("2054", "INDUSTRIA EXEMPLO S.A."),
    }}


NATUREZA = {"11222333": "2062", "44555666": "2135", "77888999": "2046", "55666777": "2062", "99888777": "2062",
            "66555444": "2054", "33444555": "2054"}
OPCAO_MEI = {"44555666": "S", "11222333": "N"}
SOCIOS = {"11222333": [1, "2"], "55666777": [2, "misto"], "99888777": [3, "2"]}


def test_classificacao_da_amostra_aplica_os_tres_sinais_e_o_repetido():
    r = m15.classificar_amostra(_amostra(), NATUREZA, OPCAO_MEI, SOCIOS, repetidos=frozenset({"33444555"}))
    assert (r["fornecedores_distintos"], r["visiveis"], r["mascarados"]) == (9, 1, 8)
    assert r["por_classe"] == {p.MEI: 3, p.UMA_PESSOA: 3, p.SEM_CONFIRMACAO: 2, p.PESSOA_JURIDICA: 1}
    assert r["pelo_cadastro_so"] == {"visiveis": 4, "por_classe": {
        p.PESSOA_JURIDICA: 4, p.SEM_CONFIRMACAO: 2, p.UMA_PESSOA: 2, p.MEI: 1}}
    assert r["mascarados_por_sinal_da_compra"] == {
        "natureza 2135 informada na compra e razão social no formato de firma individual": 1,
        "natureza 2305 informada na compra": 1,
        "razão social no formato de firma individual": 1}
    assert r["repetidos_em_empresas_na_amostra"] == 1
    motivos = {(m["classe"], m["motivo"]): m["fornecedores"] for m in r["por_motivo"]}
    assert motivos[(p.SEM_CONFIRMACAO, "CNPJ básico repetido em Empresas")] == 1
    assert motivos[(p.UMA_PESSOA, "o cadastro exibiria; natureza 2305 informada na compra")] == 1
    assert motivos[(p.PESSOA_JURIDICA, "demais naturezas")] == 1
    assert (r["fora_da_base"], r["natureza_fora_da_tabela"]) == (1, 0)
    assert r["linhas_da_amostra_por_classe"][p.UMA_PESSOA] == 5
    assert r["por_natureza"]["2062"] == {p.MEI: 2, p.UMA_PESSOA: 2}
    assert r["natureza_da_fonte_contra_a_do_cadastro"] == {"igual": 4, "diferente": 3, "fora da base": 1,
                                                           "repetido em Empresas": 1}
    # O repetido (2054 na primeira linha) não soma em 2054; só o fornecedor de natureza 2305 informada soma.
    assert r["por_natureza"]["repetido em Empresas"] == {p.SEM_CONFIRMACAO: 1}
    assert r["por_natureza"]["2054"] == {p.UMA_PESSOA: 1}
    assert r["naturezas_que_mudaram"] == {"2054 -> 2046": 1, "2135 -> 2062": 1, "2305 -> 2054": 1}
    assert r["opcao_pelo_mei"] == {"fora do Simples": 6, "N": 2, "S": 1}
    assert r["limitadas_por_quadro_de_socios"] == {"1 sócio(s), tipo 2": 2, "2 sócio(s), tipo misto": 1,
                                                   "3+ sócio(s), tipo 2": 1}
    transicoes = r["classe_pela_natureza_da_fonte_contra_classe_so_pelo_cadastro"]
    assert transicoes[f"{p.MEI} -> {p.PESSOA_JURIDICA}"] == 1
    assert transicoes[f"{p.PESSOA_JURIDICA} -> {p.SEM_CONFIRMACAO}"] == 1


@pytest.mark.parametrize("primeira", ["2062", "2054"])
def test_repetido_nao_entra_nos_agregados_pela_natureza_da_primeira_linha(primeira):
    # A ordem das linhas repetidas decide qual natureza ficou guardada; os agregados não podem depender dela.
    amostra = {"linhas": 1, "fornecedores": {cnpj("556667770001"): _fornecedor("2054", "MERCADO EXEMPLO LTDA")}}
    r = m15.classificar_amostra(amostra, {"55666777": primeira}, {}, {"55666777": [1, "2"]},
                                repetidos=frozenset({"55666777"}))
    assert r["por_classe"] == {p.SEM_CONFIRMACAO: 1}
    assert r["por_natureza"] == {"repetido em Empresas": {p.SEM_CONFIRMACAO: 1}}
    assert r["natureza_da_fonte_contra_a_do_cadastro"] == {"repetido em Empresas": 1}
    assert r["naturezas_que_mudaram"] == {} and r["limitadas_por_quadro_de_socios"] == {}


def test_sem_sinal_na_compra_vale_o_cadastro():
    amostra = {"linhas": 1, "fornecedores": {cnpj("556667770001"): _fornecedor("2062", "MERCADO EXEMPLO LTDA")}}
    r = m15.classificar_amostra(amostra, {"55666777": "2062"}, {}, {"55666777": [2, "misto"]})
    assert (r["visiveis"], r["mascarados_por_sinal_da_compra"]) == (1, {})


def test_um_registro_com_sinal_mascara_o_fornecedor_inteiro():
    dados = _fornecedor("2062", "MERCADO EXEMPLO LTDA", 2)
    dados["registros"].add(("2135", "MERCADO EXEMPLO LTDA"))
    dados["naturezas"].add("2135")
    amostra = {"linhas": 2, "fornecedores": {cnpj("556667770001"): dados}}
    r = m15.classificar_amostra(amostra, {"55666777": "2062"}, {}, {"55666777": [2, "misto"]})
    assert r["por_classe"] == {p.MEI: 1}


def test_classificacao_nao_traz_cnpj_raiz_nem_nome():
    r = m15.classificar_amostra(_amostra(), NATUREZA, OPCAO_MEI, SOCIOS, repetidos=frozenset({"33444555"}))
    texto = json.dumps(r, ensure_ascii=False)
    for documento in _amostra()["fornecedores"]:
        assert documento not in texto and documento[:8] not in texto
    assert "EXEMPLO" not in texto and "12345678901" not in texto


@pytest.mark.parametrize("perfil,veredito", [
    ({"bytes_fora_do_ascii": 0, "valido_em_utf8": True, "bytes_de_controle_c1": 0}, "só ASCII"),
    ({"bytes_fora_do_ascii": 5, "valido_em_utf8": True, "bytes_de_controle_c1": 0}, "contraria"),
    ({"bytes_fora_do_ascii": 5, "valido_em_utf8": False, "bytes_de_controle_c1": 2}, "cp1252"),
    ({"bytes_fora_do_ascii": 5, "valido_em_utf8": False, "bytes_de_controle_c1": 0}, "compatível com latin-1"),
])
def test_veredito_da_codificacao(perfil, veredito):
    assert veredito in m15._codificacao(perfil)


@pytest.mark.parametrize("ocorrencias,mesmo,seguidas", [
    ([("Empresas2.zip", 10), ("Empresas2.zip", 11)], True, True),
    ([("Empresas2.zip", 11), ("Empresas2.zip", 10)], True, True),
    ([("Empresas2.zip", 10), ("Empresas2.zip", 12)], True, False),
    ([("Empresas2.zip", 10), ("Empresas3.zip", 11)], False, False),
])
def test_forma_da_repeticao_nao_leva_arquivo_nem_linha(ocorrencias, mesmo, seguidas):
    detalhe = {"ocorrencias": [{"arquivo": a, "linha": n} for a, n in ocorrencias],
               "colunas_diferentes": ["porte"], "na_amostra_da_medicao_7": False}
    forma = m15.forma_da_repeticao(detalhe)
    assert forma == {"ocorrencias": 2, "mesmo_arquivo": mesmo, "linhas_seguidas": seguidas,
                     "colunas_diferentes": ["porte"], "na_amostra_da_medicao_7": False}
    assert "Empresas" not in json.dumps(forma)


def test_valor_diferente_do_mesmo_cnpj_em_dois_arquivos_para():
    total = {"11222333": "2062"}
    m15._juntar_valores(total, {"11222333": "2062", "44555666": "2135"}, "Empresas")
    assert total == {"11222333": "2062", "44555666": "2135"}
    with pytest.raises(m15.MedicaoInterrompida, match="dois arquivos de Empresas"):
        m15._juntar_valores(total, {"11222333": "2240"}, "Empresas")


def test_passo_desconhecido_nao_roda_nada(capsys):
    assert m15.main(["tudo"]) == 2 and m15.main([]) == 2
    assert "baixar|conferir|repetidos|socios|resultado" in capsys.readouterr().err


def test_mes_e_pasta_sao_fixos_e_ficam_fora_do_git():
    assert m15.MES == "2026-11"
    assert m15.PASTA_DO_MES.parts[-3:] == ("dados", "cnpj", "2026-11")


def test_memoria_do_processo_e_medida():
    medida = m15.memoria()
    assert medida["pico_mib"] and medida["pico_mib"] > 1


# --- Leitura conferida dos arquivos em disco ---

def _zip_de_empresas(tmp_path, linhas=40):
    saida = io.BytesIO()
    conteudo = "".join(f'"{i:08d}";"EMPRESA EXEMPLO";"2062";"49";"1,00";"01";""\r\n' for i in range(linhas))
    with zipfile.ZipFile(saida, "w", compression=zipfile.ZIP_DEFLATED) as arquivo:
        arquivo.writestr("K3241.EMPRECSV", conteudo.encode("latin-1"))
    caminho = tmp_path / "Empresas0.zip"
    caminho.write_bytes(saida.getvalue())
    return caminho


def test_sha256_confere_com_o_diretorio_central_cruzando_a_fronteira_de_bloco(tmp_path):
    caminho = _zip_de_empresas(tmp_path)
    dados = caminho.read_bytes()
    central = dados.index(b"PK\x01\x02")
    # O bloco termina 6 bytes depois da assinatura do diretório central; o resto vem nos blocos seguintes.
    tamanho_do_bloco = central + 10
    assert len(dados) > tamanho_do_bloco  # o fim do diretório central fica em blocos que o leitor não pede
    sha = hashlib.sha256(dados).hexdigest()
    resultado = m15.ler_conferido(caminho, sha, lambda blocos: cad.ler_empresas(blocos, {"00000007"}),
                                  tamanho_do_bloco=tamanho_do_bloco)
    assert resultado == {"00000007": "2062"}
    with pytest.raises(m15.MedicaoInterrompida, match="SHA-256"):
        m15.ler_conferido(caminho, "0" * 64, lambda blocos: cad.ler_empresas(blocos, set()),
                          tamanho_do_bloco=tamanho_do_bloco)


def test_arquivo_e_fechado_quando_o_leitor_para_com_erro(tmp_path):
    caminho = _zip_de_empresas(tmp_path)

    def leitor(blocos):
        next(blocos)
        raise cad.ArquivoInvalido("parou")

    with pytest.raises(cad.ArquivoInvalido):
        m15.ler_conferido(caminho, "x", leitor, tamanho_do_bloco=16)
    caminho.unlink()  # no Windows, falha se o arquivo ainda estiver aberto
    assert not caminho.exists()


# --- Passos com rede falsa e pastas temporárias ---

class _ColetorFalso:
    def __init__(self):
        self.requisicoes = 0

    def orcamento(self):
        return {m15.DOMINIO: {"requisicoes": self.requisicoes}}


class _MedicaoFalsa:
    def __init__(self):
        self.coletor = _ColetorFalso()


def _pastas_temporarias(monkeypatch, tmp_path):
    monkeypatch.setattr(m15, "PASTA_DO_MES", tmp_path)
    monkeypatch.setattr(m15, "MANIFESTO", tmp_path / "manifesto.json")
    monkeypatch.setattr(m15, "CONFERENCIA", tmp_path / "conferencia.json")
    monkeypatch.setattr(m15, "REPETIDOS", tmp_path / "repetidos.json")


def test_baixar_registra_a_execucao_e_as_requisicoes_mesmo_quando_para(monkeypatch, tmp_path):
    _pastas_temporarias(monkeypatch, tmp_path)
    medicao = _MedicaoFalsa()
    listagem = [{"nome": f"Empresas{i}.zip", "bytes": 10, "etag": f"e{i}", "pasta": False} for i in range(3)]

    def listar(m):
        m.coletor.requisicoes += 1
        return "https://arquivos.exemplo/dav/", listagem, "2026-11-28T00:00:00Z"

    def baixar_um(coletor, url, entrada, pasta):
        coletor.requisicoes += 3 if entrada["nome"] == "Empresas1.zip" else 1
        if entrada["nome"] == "Empresas1.zip":
            raise m15.ErroDeColeta("caiu três vezes")
        return {"nome": entrada["nome"], "segundos": 1, "tentativas": 1, "bytes_descompactados": 1}

    monkeypatch.setattr(m15, "Medicao", lambda: medicao)
    monkeypatch.setattr(m15, "listar_mes", listar)
    monkeypatch.setattr(m15, "conferir_espaco", lambda pasta, necessario: 50 * 1024 ** 3)
    monkeypatch.setattr(m15, "baixar_arquivo", baixar_um)
    with pytest.raises(m15.ErroDeColeta):
        m15.baixar()
    manifesto = json.loads((tmp_path / "manifesto.json").read_text(encoding="utf-8"))
    execucao, = manifesto["execucoes"]
    assert execucao["requisicoes_a_receita"] == 5 and execucao["baixados"] == ["Empresas0.zip"]
    assert execucao["parou_em"] == "ErroDeColeta" and list(manifesto["arquivos"]) == ["Empresas0.zip"]


def test_baixar_que_para_na_listagem_tambem_registra(monkeypatch, tmp_path):
    _pastas_temporarias(monkeypatch, tmp_path)
    medicao = _MedicaoFalsa()

    def listar(m):
        m.coletor.requisicoes += 1
        raise m15.ListagemInvalida("PROPFIND devolveu 404")

    monkeypatch.setattr(m15, "Medicao", lambda: medicao)
    monkeypatch.setattr(m15, "listar_mes", listar)
    with pytest.raises(m15.ListagemInvalida):
        m15.baixar()
    execucao, = json.loads((tmp_path / "manifesto.json").read_text(encoding="utf-8"))["execucoes"]
    assert (execucao["requisicoes_a_receita"], execucao["parou_em"]) == (1, "ListagemInvalida")


def test_repetidos_nao_rele_arquivo_quando_conferir_nao_achou_nenhum(monkeypatch, tmp_path):
    _pastas_temporarias(monkeypatch, tmp_path)
    (tmp_path / "manifesto.json").write_text(json.dumps({"mes": "2026-11", "arquivos": {}}), encoding="utf-8")
    (tmp_path / "conferencia.json").write_text(json.dumps({
        "basicos_repetidos_em_empresas": [], "amostra": {"interesse": []},
        "Empresas": {"cnpjs_basicos_repetidos": 0}}), encoding="utf-8")

    def proibido(*args, **kwargs):
        raise AssertionError("releu arquivo sem repetido")

    monkeypatch.setattr(m15, "ler_conferido", proibido)
    m15.repetidos()
    gravado = json.loads((tmp_path / "repetidos.json").read_text(encoding="utf-8"))
    assert (gravado["repetidos"], gravado["cnpjs_basicos"], gravado["detalhe"]) == (0, 0, [])


def _empresas_com_repetido(monkeypatch, tmp_path, repetidos_na_conferencia=("44555666",), repeticoes=1):
    _pastas_temporarias(monkeypatch, tmp_path)
    monkeypatch.setitem(m15.ARQUIVOS_POR_GRUPO, "Empresas", 1)
    saida = io.BytesIO()
    conteudo = ('"11222333";"EMPRESA EXEMPLO";"2062";"49";"1,00";"01";""\r\n'
                '"44555666";"OUTRA EXEMPLO";"2054";"49";"1,00";"05";""\r\n'
                '"44555666";"OUTRA EXEMPLO ME";"2135";"50";"1,00";"01";""\r\n')
    with zipfile.ZipFile(saida, "w", compression=zipfile.ZIP_DEFLATED) as arquivo:
        arquivo.writestr("K3241.EMPRECSV", conteudo.encode("latin-1"))
    (tmp_path / "Empresas0.zip").write_bytes(saida.getvalue())
    registro = {"nome": "Empresas0.zip", "bytes": len(saida.getvalue()),
                "sha256": hashlib.sha256(saida.getvalue()).hexdigest()}
    (tmp_path / "manifesto.json").write_text(json.dumps({"mes": "2026-11", "arquivos": {"Empresas0.zip": registro}}),
                                             encoding="utf-8")
    (tmp_path / "conferencia.json").write_text(json.dumps({
        "basicos_repetidos_em_empresas": list(repetidos_na_conferencia), "amostra": {"interesse": ["11222333"]},
        "Empresas": {"cnpjs_basicos_repetidos": repeticoes}}), encoding="utf-8")


def test_repetidos_para_se_o_repetido_nao_aparece_duas_vezes(monkeypatch, tmp_path):
    _empresas_com_repetido(monkeypatch, tmp_path, repetidos_na_conferencia=("11222333",))
    with pytest.raises(m15.MedicaoInterrompida, match="aparece 1 vez"):
        m15.repetidos()


def test_repetidos_para_se_a_contagem_difere_da_do_conferir(monkeypatch, tmp_path):
    _empresas_com_repetido(monkeypatch, tmp_path, repeticoes=2)
    with pytest.raises(m15.MedicaoInterrompida, match="achou 1 repetições e o 'conferir' contou 2"):
        m15.repetidos()


def test_repetidos_acha_as_linhas_e_as_colunas_que_diferem(monkeypatch, tmp_path):
    _empresas_com_repetido(monkeypatch, tmp_path)
    m15.repetidos()
    gravado = json.loads((tmp_path / "repetidos.json").read_text(encoding="utf-8"))
    detalhe, = gravado["detalhe"]
    assert detalhe["ocorrencias"] == [{"arquivo": "Empresas0.zip", "linha": 2}, {"arquivo": "Empresas0.zip", "linha": 3}]
    assert detalhe["colunas_diferentes"] == ["razao_social", "natureza_juridica", "qualificacao_do_responsavel", "porte"]
    assert detalhe["na_amostra_da_medicao_7"] is False
    assert "44555666" not in json.dumps(gravado) and "EXEMPLO" not in json.dumps(gravado)


def test_socios_sem_listagem_no_manifesto_para_antes_da_rede(monkeypatch, tmp_path):
    _pastas_temporarias(monkeypatch, tmp_path)
    (tmp_path / "manifesto.json").write_text(json.dumps({"mes": "2026-11", "arquivos": {}}), encoding="utf-8")
    (tmp_path / "conferencia.json").write_text(json.dumps({"amostra": {"interesse": []}}), encoding="utf-8")
    monkeypatch.setattr(m15, "Coletor", lambda *a, **k: pytest.fail("abriu o coletor"))
    with pytest.raises(m15.MedicaoInterrompida, match="listagem"):
        m15.socios()
