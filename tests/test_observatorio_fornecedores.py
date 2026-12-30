"""Mascaramento, contagem de fornecedores distintos e lista de quem fornece. Fornecedores fictícios, sem rede."""
import pytest

from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from observatorio import fornecedores as f
from observatorio import precos
from tests import ficticio
from tests.ficticio import registro

CLASSE_POR_REGISTRO = {
    1: p.PESSOA_JURIDICA, 31: p.PESSOA_JURIDICA, 49: p.PESSOA_JURIDICA,
    35: p.PESSOA_FISICA, 48: p.PESSOA_FISICA,            # CPF; nome sem documento
    37: p.MEI, 38: p.UMA_PESSOA, 39: p.MEI, 40: p.MEI,   # a matriz acompanha a filial
    41: p.SEM_CONFIRMACAO, 42: p.ESTRANGEIRO, 43: p.ESTRANGEIRO, 44: p.ESTRANGEIRO, 45: p.NAO_RECONHECIDO,
    46: p.NAO_IDENTIFICADO, 47: p.NAO_IDENTIFICADO}


def tratar(registros: list[dict], cadastro=None):
    """As linhas, com o fornecedor aplicado, por chave; e o resultado da identificação."""
    juncao = precos.juntar([registros])["registros"]
    linhas = precos.tratar(juncao)
    fornecedores = f.aplicar(linhas, juncao, cadastro if cadastro is not None else ficticio.cadastro())
    return {linha["registro"]: linha for linha in linhas}, fornecedores


# ---------- classes ----------

def test_classe_de_cada_tipo_de_fornecedor():
    linhas, _ = tratar(ficticio.registros())
    assert {chave: linhas[chave]["fornecedor_classe"] for chave in CLASSE_POR_REGISTRO} == CLASSE_POR_REGISTRO


def test_so_pessoa_juridica_confirmada_tem_nome_e_documento():
    linhas, fornecedores = tratar(ficticio.registros())
    for linha in linhas.values():
        exibido = linha["fornecedor_classe"] == p.PESSOA_JURIDICA
        assert (linha["fornecedor_nome"] is not None) is exibido and (linha["fornecedor_documento"] is not None) is exibido
    exibidos = {publico["documento"] for publico in fornecedores.publicos if publico["documento"]}
    assert exibidos == {ficticio.DISTRIBUIDORA, ficticio.INDUSTRIA, ficticio.HOSTIL}


def test_sem_cruzamento_ninguem_tem_nome():
    linhas, fornecedores = tratar(ficticio.registros(), f.SEM_CADASTRO)
    assert all(linha["fornecedor_nome"] is None and linha["fornecedor_documento"] is None for linha in linhas.values())
    assert linhas[1]["fornecedor_classe"] == p.SEM_CONFIRMACAO  # "LTDA" na razão social não basta
    assert all(publico["nome"] is None for publico in fornecedores.publicos)


def test_nome_do_cadastro_quando_a_compra_traz_mais_de_um():
    linhas, _ = tratar(ficticio.registros())
    assert {linhas[chave]["fornecedor_nome"] for chave in (31, 32, 33, 34)} == {"INDUSTRIA EXEMPLO S.A."}


def test_nome_da_compra_mais_recente_com_ressalva_quando_o_cadastro_nao_traz():
    registros = [registro(1, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="EXEMPLO ANTIGA SA", dataCompra="2024-01-01"),
                 registro(2, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="EXEMPLO NOVA SA", dataCompra="2026-01-01")]
    linhas, fornecedores = tratar(registros, f.CadastroDoMes(natureza=ficticio.NATUREZA))
    assert linhas[1]["fornecedor_nome"] == linhas[2]["fornecedor_nome"] == "EXEMPLO NOVA SA"
    assert fornecedores.publicos[0]["ressalva"] == p.RESSALVA_SEM_NOME_NO_CADASTRO
    lista = f.quem_fornece(list(linhas.values()), fornecedores)
    assert lista["com_nome"][0]["ressalva"] == p.RESSALVA_SEM_NOME_NO_CADASTRO


def test_razao_social_do_cadastro_com_sinal_de_uma_pessoa_mascara():
    cadastro = f.CadastroDoMes(natureza=ficticio.NATUREZA, socios=ficticio.SOCIOS,
                               ler_razoes_sociais=lambda basicos: ficticio.razoes({"33444555": "33.444.555 FULANA SECRETA DE EXEMPLO"}))
    linhas, _ = tratar([registro(1)], cadastro)
    assert linhas[1]["fornecedor_classe"] == p.MEI and linhas[1]["fornecedor_nome"] is None


def test_razao_social_so_e_lida_para_quem_a_regra_exibe():
    cadastro = ficticio.Cadastro()
    tratar(ficticio.registros(), cadastro.do_mes())
    # A matriz passa pela regra antes de a filial a mascarar; os demais mascarados nem são pedidos.
    assert cadastro.pedidos == [frozenset({"22333444", "33444555", "77888999", "88999000"})]


def test_socio_chega_so_como_numero_e_tipo():
    assert all(isinstance(quantos, int) and tipo in p.TIPOS_DE_QUADRO for quantos, tipo in ficticio.SOCIOS.values())
    com_nome = {**ficticio.SOCIOS, "33444555": [2, ficticio.NOMES_SECRETOS["socio"]]}
    with pytest.raises(m15.MedicaoInterrompida) as erro:  # um nome no lugar do tipo para o tratamento
        tratar([registro(1)], f.CadastroDoMes(natureza=ficticio.NATUREZA, socios=com_nome))
    assert ficticio.NOMES_SECRETOS["socio"] not in str(erro.value)


@pytest.mark.parametrize("campos,classe", [
    ({"tipoPessoa": "PE"}, p.ESTRANGEIRO),
    ({"tipoPessoa": "PF"}, p.PESSOA_FISICA),
    ({"tipoPessoa": "PJ"}, p.PESSOA_JURIDICA),
    ({"naturezaJuridicaId": "2135"}, p.MEI),
    ({"naturezaJuridicaId": "2305"}, p.UMA_PESSOA),
    ({"niFornecedor": "***.456.789-**"}, p.PESSOA_FISICA),
    ({"niFornecedor": "estrangeiro"}, p.ESTRANGEIRO),
    ({"niFornecedor": ficticio.PASSAPORTE}, p.NAO_RECONHECIDO),
    ({"niFornecedor": ficticio.PASSAPORTE, "tipoPessoa": "PE"}, p.ESTRANGEIRO),
    ({"niFornecedor": ficticio.DISTRIBUIDORA[:-1] + str((int(ficticio.DISTRIBUIDORA[-1]) + 1) % 10)}, p.NAO_RECONHECIDO),
    ({"nomeFornecedor": f"FULANA DE EXEMPLO {ficticio.CPF}"}, p.MEI),
    ({"nomeFornecedor": None}, p.SEM_CONFIRMACAO),
])
def test_sinais_da_propria_compra(campos, classe):
    linhas, _ = tratar([registro(1, **campos)])
    assert linhas[1]["fornecedor_classe"] == classe


def test_um_registro_com_sinal_mascara_o_fornecedor_inteiro():
    linhas, _ = tratar([registro(1), registro(2, nomeFornecedor="33.444.555 FULANA SECRETA DE EXEMPLO")])
    assert linhas[1]["fornecedor_classe"] == linhas[2]["fornecedor_classe"] == p.MEI


def test_filial_e_mascarada_junto_com_a_matriz():
    matriz = registro(1, niFornecedor=ficticio.MATRIZ, nomeFornecedor=ficticio.NOMES_SECRETOS["matriz"])
    filial = registro(2, niFornecedor=ficticio.FILIAL, nomeFornecedor=f"88.999.000 {ficticio.NOMES_SECRETOS['filial']}")
    assert tratar([matriz])[0][1]["fornecedor_classe"] == p.PESSOA_JURIDICA  # sozinha, a regra a exibe
    linhas, fornecedores = tratar([matriz, filial])
    assert linhas[1]["fornecedor_classe"] == linhas[2]["fornecedor_classe"] == p.MEI
    assert len(fornecedores.publicos) == 2  # continuam dois fornecedores


# ---------- marca ----------

@pytest.mark.parametrize("marca,omitida", [
    ("MARCA EXEMPLO", False), (None, False), ("MODELO 2000", False),
    ("Reservada", True),                       # palavra da razão social do próprio fornecedor
    ("cicrana azul", True),
    ("MATERIAIS LTDA", False),                 # palavras que servem a qualquer empresa
    (f"cnpj {ficticio.SLU}", True),
    ("11.222.333/0001-" + ficticio.SLU[-2:], True),
    (ficticio.CPF, True),
    ("beltrano oculto, de exemplo", True),     # nome inteiro de outro fornecedor mascarado
])
def test_marca_que_identifica_um_mascarado_e_omitida(marca, omitida):
    registros = [registro(1, niFornecedor=ficticio.SLU, nomeFornecedor=ficticio.NOMES_SECRETOS["slu"], marca=marca),
                 registro(2, niFornecedor=ficticio.MEI, nomeFornecedor=f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}"),
                 registro(3, niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["mei"])]
    linhas, _ = tratar(registros)
    assert linhas[1]["marca_omitida"] is omitida
    assert linhas[1]["marca"] == (None if omitida else marca)


def test_marca_igual_ao_nome_de_empresa_exibida_continua():
    linhas, _ = tratar([registro(1, marca="MODELO")])
    assert linhas[1]["marca"] == "MODELO" and linhas[1]["marca_omitida"] is False


# ---------- guarda ----------

GUARDA = f.Guarda(
    nomes_mascarados=[ficticio.NOMES_SECRETOS["pf"], f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}",
                      f"{ficticio.NOMES_SECRETOS['filial']} {ficticio.CPF}", "EXEMPLAR", "INDUSTRIA EXEMPLO"],
    documentos_mascarados=[(ficticio.SLU, m16.CNPJ_NUMERICO), (ficticio.CPF, m16.CPF), ("ESTRANGEIRO", m16.OUTRO),
                           (ficticio.PASSAPORTE, m16.OUTRO)],
    nomes_exibidos=["INDUSTRIA EXEMPLO DO NORTE SA"])


@pytest.mark.parametrize("texto,achado", [
    ("nada a declarar", None), ("fornecedor estrangeiro", None), ("fulana", None),
    ("venda de Fulana  Secreta, de Exêmplo.", "nome"),
    ("FULANA-SECRETA-DE-EXEMPLO", "nome"),
    (ficticio.NOMES_SECRETOS["mei"], "nome"),               # nome de MEI sem a raiz de CNPJ na frente
    (ficticio.NOMES_SECRETOS["filial"], "nome"),            # nome sem o CPF no fim
    ("Exemplar", "nome"), ("um exemplar do edital", None),  # nome de uma palavra só vale sozinho
    ("INDUSTRIA EXEMPLO", "nome"), ("INDUSTRIA EXEMPLO DO NORTE SA", None),  # parte do nome de quem pode aparecer
    (f"doc {ficticio.SLU}", "documento"),
    ("11.222.333/0001-" + ficticio.SLU[-2:], "documento"),
    (ficticio.PASSAPORTE.lower(), "documento"),
    ("12345678909", "documento"),                           # qualquer coisa com a forma de CPF, mesmo desconhecida
    ("0,12345678901", "documento"),
    ("1,12345678901", "documento"),
    ("11.222.333", "raiz de CNPJ"),
    ("07001405900422025", None), (ficticio.DISTRIBUIDORA, None),
])
def test_guarda_reconhece_nome_e_documento_mascarados(texto, achado):
    assert GUARDA.achado(texto) == achado


# ---------- quem fornece ----------

def test_lista_conta_fornecedores_distintos_e_parcela_dos_precos():
    linhas, fornecedores = tratar(ficticio.registros())
    do_codigo = [linha for linha in linhas.values() if linha["codigo"] == 100 and precos.comparavel(linha)]
    lista = f.quem_fornece(do_codigo, fornecedores)
    total = len(do_codigo)
    por_classe = {linha["classe"]: (linha["fornecedores"], linha["precos"]) for linha in lista["sem_nome"]}
    assert por_classe == {
        p.PESSOA_FISICA: (2, 3),        # a mesma pessoa em dois preços e uma sem documento
        p.MEI: (3, 3), p.UMA_PESSOA: (1, 1), p.SEM_CONFIRMACAO: (1, 1),
        p.ESTRANGEIRO: (3, 3),          # a palavra ESTRANGEIRO não aponta um só: cada registro conta como um
        p.NAO_RECONHECIDO: (1, 1),
        p.NAO_IDENTIFICADO: (2, 2)}     # documento ausente, idem
    assert [linha["classe"] for linha in lista["sem_nome"]] == [c for c in p.MASCARADOS if c in por_classe]
    com_nome = {linha["documento"]: linha["precos"] for linha in lista["com_nome"]}
    assert com_nome == {ficticio.DISTRIBUIDORA: 34, ficticio.INDUSTRIA: 5, ficticio.HOSTIL: 1}
    assert lista["precos"] == total == sum(com_nome.values()) + sum(n for _, n in por_classe.values())
    assert lista["fornecedores"] == 3 + sum(n for n, _ in por_classe.values())
    for linha in lista["com_nome"] + lista["sem_nome"]:
        assert linha["parcela"] == round(linha["precos"] / total, 4)
    assert lista["demais_com_nome"] is None


def test_lista_ordena_por_precos_e_soma_quem_passa_do_limite():
    linhas, fornecedores = tratar(ficticio.registros())
    do_codigo = [linha for linha in linhas.values() if linha["codigo"] == 100 and precos.comparavel(linha)]
    lista = f.quem_fornece(do_codigo, fornecedores, limite=1)
    assert [linha["documento"] for linha in lista["com_nome"]] == [ficticio.DISTRIBUIDORA]
    assert lista["demais_com_nome"] == {"fornecedores": 2, "precos": 6, "parcela": round(6 / len(do_codigo), 4)}


def test_lista_nao_traz_nada_que_ligue_a_um_mascarado():
    linhas, fornecedores = tratar(ficticio.registros())
    lista = f.quem_fornece([linha for linha in linhas.values() if precos.comparavel(linha)], fornecedores)
    for linha in lista["sem_nome"]:
        assert set(linha) == {"classe", "fornecedores", "precos", "parcela"}
    assert not any(segredo in str(lista) for segredo in ficticio.DOCUMENTOS_SECRETOS + ficticio.PALAVRAS_SECRETAS)


# ---------- cadastro em disco ----------

def _cadastro_em_disco(monkeypatch, conferido, socios):
    partes = {m16.CONFERENCIA: {"interesse": conferido, "natureza": ficticio.NATUREZA, "opcao_mei": ficticio.OPCAO_MEI,
                                "basicos_repetidos_em_empresas": ["55666777"]},
              m16.SOCIOS: {"interesse": socios, "contagem": ficticio.SOCIOS}, m15.MANIFESTO: {}}
    monkeypatch.setattr(m15, "_ler_json", lambda caminho, passo: partes[caminho])


def test_cadastro_local_para_quando_falta_fornecedor_no_cruzamento(monkeypatch):
    registros = precos.juntar([[registro(1), registro(2, niFornecedor=ficticio.INDUSTRIA)]])["registros"]
    todos = ["33444555", "22333444"]
    for conferido, socios in ((todos[:1], todos), (todos, todos[:1])):
        _cadastro_em_disco(monkeypatch, conferido, socios)
        with pytest.raises(f.CruzamentoIncompleto) as erro:
            f.cadastro_local(registros)
        assert "22333444" not in str(erro.value)
    _cadastro_em_disco(monkeypatch, todos, todos)
    cadastro = f.cadastro_local(registros)
    assert (cadastro.mes, cadastro.repetidos, cadastro.socios) == (m15.MES, frozenset({"55666777"}), ficticio.SOCIOS)
