"""Testes da medição 16 sem rede e sem os arquivos da Receita. CNPJs, CPFs, nomes e naturezas fictícios."""
import json
from collections import Counter

import pytest

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from investigacao.coleta import Coletor
from investigacao.comum import Medicao
from investigacao.documento import digitos_verificadores_cnpj


def cnpj(base12: str) -> str:
    return base12 + digitos_verificadores_cnpj(base12)


def _registro(chave, ni, nome, criterio="V", codigo=100, data="2025-03-10", item=None):
    return {"idItemCompra": chave, "idCompraItem": item or f"compra-{chave}", "niFornecedor": ni,
            "nomeFornecedor": nome, "criterioJulgamento": criterio, "percentualMaiorDesconto": 0,
            "codigoItemCatalogo": codigo, "dataCompra": data, "precoUnitario": 1.0}


@pytest.mark.parametrize("valor,forma", [
    (cnpj("112223330001"), m16.CNPJ_NUMERICO),
    ("11.222.333/0001-" + cnpj("112223330001")[-2:], m16.CNPJ_NUMERICO),
    (cnpj("12ABC3450001"), m16.CNPJ_ALFANUMERICO),
    (cnpj("12ABC3450001").lower(), m16.CNPJ_ALFANUMERICO),
    ("12345678901", m16.CPF),
    ("***.456.789-**", m16.MASCARADO_NA_FONTE),
    (None, m16.VAZIO), ("", m16.VAZIO), ("  ", m16.VAZIO), ("\t", m16.VAZIO),
    ("ESTRANGEIRO", m16.OUTRO),
    ("123456789", m16.OUTRO),
    ("EX123456789", m16.OUTRO),
    (cnpj("112223330001")[:-1] + str((int(cnpj("112223330001")[-1]) + 1) % 10), m16.OUTRO),  # verificador errado
    ("00000000000000", m16.OUTRO),
])
def test_forma_do_identificador(valor, forma):
    assert m16.forma_do_identificador(valor) == forma


@pytest.mark.parametrize("valor,descricao", [
    ("ESTRANGEIRO", "a palavra ESTRANGEIRO no lugar do documento"),
    ("estrangeiro", "a palavra ESTRANGEIRO no lugar do documento"),
    ("EX123456789", "11 posições: AA999999999"),
    ("123456789", "9 posições: 999999999"),
    ("12#34", "5 posições: 99x99"),
])
def test_descrever_outro_mostra_o_desenho_sem_o_conteudo(valor, descricao):
    assert m16.descrever_outro(valor) == descricao


def test_juntar_registros_conta_uma_vez_o_mesmo_registro_em_duas_consultas():
    a, b = _registro(1, "x", "y"), _registro(2, "x", "y", item="compra-1")
    lidos = m16.juntar_registros([("código", [a, b]), ("PDM", [dict(a)])])
    assert set(lidos["registros"]) == {1, 2} and lidos["linhas"] == 3
    assert lidos["itens_de_compra_com_mais_de_um_registro"] == 1  # 1 e 2 são do mesmo item de compra
    assert lidos["por_origem"]["PDM"] == {"codigos_ou_pdms": 1, "linhas": 1, "registros_distintos": 1}


def test_juntar_registros_para_com_a_mesma_chave_e_outro_conteudo():
    with pytest.raises(m16.MedicaoInterrompida, match="mesmo idItemCompra"):
        m16.juntar_registros([("a", [_registro(1, "x", "y")]), ("b", [_registro(1, "x", "outro nome")])])


@pytest.mark.parametrize("chave", [None, "1", 1.0, True])
def test_juntar_registros_para_sem_chave_inteira(chave):
    with pytest.raises(m16.MedicaoInterrompida, match="sem idItemCompra"):
        m16.juntar_registros([("a", [_registro(chave, "x", "y")])])


# --- Medição com fornecedores fictícios ---

A = cnpj("112223330001")  # limitada de um sócio pessoa física: o cadastro mascara
B = cnpj("223334440001")  # sociedade anônima: visível, com a razão social escrita de dois jeitos
C = cnpj("334445550001")  # limitada de dois sócios, mas uma razão social de firma individual
D = cnpj("445556660001")  # fora da base
E = cnpj("556667770001")  # repetido em Empresas
I = cnpj("667778880001")  # MEI, com razão social de firma individual
CPF_FICTICIO = "12345678901"
NATUREZA = {"11222333": "2062", "22333444": "2054", "33444555": "2062", "55666777": "2054", "66777888": "2135"}
OPCAO_MEI = {"66777888": "S", "11222333": "N"}
SOCIOS = {"11222333": [1, "2"], "33444555": [2, "misto"]}
REPETIDOS = frozenset({"55666777"})
NOMES = ["MERCADO EXEMPLO LTDA", "Industria Exemplo S.A.", "INDUSTRIA EXEMPLO S/A", "33.444.555 FULANA DE EXEMPLO",
         "FULANA DE EXEMPLO LTDA", "COMERCIO EXEMPLO LTDA", "EXEMPLO REPETIDO SA", "FULANO DE EXEMPLO",
         "EXEMPLO FOREIGN INC", "BELTRANA DE EXEMPLO", "66.777.888 BELTRANO DE EXEMPLO"]


def _registros(origem="teste"):
    registros, chave = [], iter(range(1, 1000))
    registros += [_registro(next(chave), A, NOMES[0], codigo=100) for _ in range(10)]
    registros += [_registro(next(chave), B, NOMES[1], codigo=100) for _ in range(5)]
    registros += [_registro(next(chave), B, NOMES[2], codigo=100) for _ in range(5)]
    registros += [_registro(next(chave), B, NOMES[1], codigo=200) for _ in range(20)]
    registros += [_registro(next(chave), C, NOMES[3], criterio="D", data="2022-01-05"),
                  _registro(next(chave), C, NOMES[4], criterio="0")]
    # Os demais ficam no código 300, com menos de 20 preços.
    registros += [_registro(next(chave), D, NOMES[5], codigo=300, data="2022-06-01"),
                  _registro(next(chave), D, NOMES[5], codigo=300, data=None)]
    registros += [_registro(next(chave), E, NOMES[6], codigo=300)]
    registros += [_registro(next(chave), CPF_FICTICIO, NOMES[7], codigo=300),
                  _registro(next(chave), "ESTRANGEIRO", NOMES[8], codigo=300),
                  _registro(next(chave), "***.456.789-**", NOMES[9], codigo=300),
                  _registro(next(chave), I, NOMES[10], codigo=300)]
    return m16.juntar_registros([(origem, registros)])


def _medir():
    lidos = _registros()
    fornecedores = m16.agrupar_fornecedores(lidos["registros"])
    medido, classe_de = m16.medir(lidos, fornecedores, NATUREZA, OPCAO_MEI, SOCIOS, REPETIDOS)
    return lidos, fornecedores, medido, classe_de


def test_formas_do_identificador_por_fornecedor_e_por_registro():
    _, fornecedores, medido, _ = _medir()
    formas = medido["identificador_do_fornecedor"]["por_forma"]
    assert formas[m16.CNPJ_NUMERICO] == {"fornecedores": 6, "registros": 46}
    assert formas[m16.CPF] == formas[m16.OUTRO] == formas[m16.MASCARADO_NA_FONTE] == {"fornecedores": 1, "registros": 1}
    assert formas[m16.VAZIO] == formas[m16.CNPJ_ALFANUMERICO] == {"fornecedores": 0, "registros": 0}
    assert medido["identificador_do_fornecedor"]["outro_por_desenho_em_registros"] == {
        "a palavra ESTRANGEIRO no lugar do documento": 1}
    assert m16.interesse(fornecedores) == {"11222333", "22333444", "33444555", "44555666", "55666777", "66777888"}


def test_classes_e_grupos_do_motivo():
    _, _, medido, classe_de = _medir()
    f = medido["fornecedores"]
    assert (f["distintos"], f["visiveis"], f["mascarados"]) == (9, 1, 8)
    assert f["por_classe"] == {p.PESSOA_FISICA: 2, p.MEI: 2, p.SEM_CONFIRMACAO: 2, p.PESSOA_JURIDICA: 1,
                               p.UMA_PESSOA: 1, p.ESTRANGEIRO: 1}
    assert f["por_grupo_do_motivo"] == {
        m16.VISIVEL: {"fornecedores": 1, "registros": 30},
        m16.PELO_CADASTRO: {"fornecedores": 2, "registros": 11},
        m16.PELA_RAZAO_SOCIAL: {"fornecedores": 1, "registros": 2},
        m16.FORA_DA_BASE: {"fornecedores": 1, "registros": 2},
        m16.REPETIDO: {"fornecedores": 1, "registros": 1},
        "CPF": {"fornecedores": 1, "registros": 1},
        "mascarado na fonte": {"fornecedores": 1, "registros": 1},
        m16.MARCADOR: {"fornecedores": 1, "registros": 1},
    }
    motivos = {(m["classe"], m["motivo"]): (m["fornecedores"], m["registros"]) for m in f["por_motivo"]}
    assert motivos[(p.MEI, "o cadastro exibiria; razão social no formato de firma individual")] == (1, 2)
    assert motivos[(p.UMA_PESSOA, "limitada com um sócio só, tipo 2")] == (1, 10)
    estrangeiro, = (chave for chave in classe_de if chave.startswith("ESTRANGEIRO#"))
    assert classe_de[B] == p.PESSOA_JURIDICA and classe_de[estrangeiro] == p.ESTRANGEIRO
    assert p.PESSOA_FISICA not in {classe_de[c] for c in classe_de if c.startswith("ESTRANGEIRO")}


def test_identificador_que_nao_aponta_um_fornecedor_conta_cada_registro():
    # Dois estrangeiros diferentes, dois registros sem documento e duas pessoas com a mesma máscara.
    registros = [_registro(1, "ESTRANGEIRO", "EXEMPLO FOREIGN INC"), _registro(2, "ESTRANGEIRO", "OTHER EXAMPLE CORP"),
                 _registro(3, None, "FULANO DE EXEMPLO"), _registro(4, "", "BELTRANO DE EXEMPLO"),
                 _registro(5, "***.456.789-**", "SICRANO DE EXEMPLO"), _registro(6, "***.456.789-**", "FULANA DE EXEMPLO"),
                 _registro(7, CPF_FICTICIO, "CICLANO DE EXEMPLO"), _registro(8, CPF_FICTICIO, "CICLANO DE EXEMPLO")]
    lidos = m16.juntar_registros([("teste", registros)])
    fornecedores = m16.agrupar_fornecedores(lidos["registros"])
    assert len(fornecedores) == 7  # o CPF repetido junta; os outros seis ficam separados
    assert all(len(dados["nomes"]) == 1 for dados in fornecedores.values())
    medido, _ = m16.medir(lidos, fornecedores, {}, {}, {})
    assert medido["fornecedores"]["distintos"] == 7
    assert medido["identificador_do_fornecedor"]["por_forma"][m16.VAZIO] == {"fornecedores": 2, "registros": 2}
    assert medido["identificador_do_fornecedor"]["sem_identificador_unico"]["registros"] == {
        "a palavra ESTRANGEIRO no lugar do documento": 2, m16.MASCARADO_NA_FONTE: 2, m16.VAZIO: 2}


def test_chave_vazia_nao_conta_como_item_nem_como_codigo():
    registros = [_registro(i, B, NOMES[1], codigo=None, item=None) for i in range(1, 25)]
    for registro in registros:
        registro["idCompraItem"] = None
    lidos = m16.juntar_registros([("teste", registros)])
    assert lidos["itens_de_compra_com_mais_de_um_registro"] == 0
    medido, _ = m16.medir(lidos, m16.agrupar_fornecedores(lidos["registros"]), NATUREZA, OPCAO_MEI, SOCIOS)
    assert medido["registros_de_preco"]["codigos_com_pelo_menos_20_precos_unitarios"]["codigos"] == 0


def test_registros_por_classe_criterio_ano_e_codigo():
    _, _, medido, _ = _medir()
    r = medido["registros_de_preco"]
    assert (r["distintos"], r["com_fornecedor_visivel"], r["com_fornecedor_mascarado"]) == (49, 30, 19)
    assert r["por_criterio_de_julgamento"]["maior desconto"] == {p.MEI: 1}
    assert r["por_criterio_de_julgamento"]["critério não confirmado"] == {p.MEI: 1}
    assert r["preco_unitario"] == {"registros": 47, "com_fornecedor_mascarado": 17, "parcela_mascarada": 0.3617}
    assert r["por_ano_da_compra"]["2022"] == {p.MEI: 1, p.SEM_CONFIRMACAO: 1}
    assert r["por_ano_da_compra"]["sem data"] == {p.SEM_CONFIRMACAO: 1}


def test_parcela_por_codigo():
    # Código 100: 10 de A (mascarados) e 10 de B; código 200: 20 de B; código 300 tem menos de 20 preços.
    _, _, medido, _ = _medir()
    assert medido["registros_de_preco"]["codigos_com_pelo_menos_20_precos_unitarios"] == {
        "codigos": 2, "parcela_mascarada_minima": 0.0, "parcela_mascarada_mediana": 0.25,
        "parcela_mascarada_maxima": 0.5, "com_mais_da_metade_mascarada": 0, "sem_nenhum_mascarado": 1}


def test_razao_social_sinal_e_mais_de_uma_por_fornecedor():
    _, _, medido, _ = _medir()
    rs = medido["razao_social"]
    assert (rs["fornecedores_com_o_sinal"], rs["o_cadastro_ja_mascarava"], rs["so_a_razao_social_mascarou"],
            rs["registros_dos_que_so_a_razao_social_mascarou"]) == (2, 1, 1, 2)
    assert rs["fornecedores_com_mais_de_uma_razao_social"] == {
        "fornecedores": 2, "registros": 32, "visiveis_antes_da_regra_do_nome": 1,
        "depois_de_tirar_acento_pontuacao_e_caixa": 1,
        "com_sinal_em_uma_razao_social_e_nao_em_outra": 1, "maximo_de_razoes_sociais_por_fornecedor": 2}
    # A razão social sozinha exibiria A (LTDA), D e E; o cadastro mascara os três. Cada transição
    # diz fornecedores e registros, que são unidades diferentes.
    transicoes = rs["classe_so_pela_razao_social_contra_classe_com_o_cadastro"]
    assert transicoes[f"{p.PESSOA_JURIDICA} -> {p.UMA_PESSOA}"] == {"fornecedores": 1, "registros": 10}
    assert transicoes[f"{p.PESSOA_JURIDICA} -> {p.SEM_CONFIRMACAO}"] == {"fornecedores": 2, "registros": 3}
    assert transicoes[f"{p.PESSOA_JURIDICA} -> {p.PESSOA_JURIDICA}"] == {"fornecedores": 1, "registros": 30}
    assert rs["liberados_pelo_cadastro"]["fornecedores"] == 0


def test_liberados_pelo_cadastro_saem_por_natureza_quadro_e_palavra_de_empresa():
    f1, f2, f3 = cnpj("771112220001"), cnpj("772223330001"), cnpj("773334440001")
    registros = [_registro(1, f1, "SUPERMERCADO EXEMPLO"), _registro(2, f2, "FULANO BELTRANO"),
                 _registro(3, f3, "COMERCIAL EXEMPLO DE ALIMENTOS"), _registro(4, B, NOMES[1])]
    lidos = m16.juntar_registros([("teste", registros)])
    natureza = {**NATUREZA, "77111222": "2062", "77222333": "2062", "77333444": "2143"}
    socios = {**SOCIOS, "77111222": [2, "2"], "77222333": [3, "2"]}
    medido, _ = m16.medir(lidos, m16.agrupar_fornecedores(lidos["registros"]), natureza, {}, socios)
    liberados = medido["razao_social"]["liberados_pelo_cadastro"]
    assert liberados["fornecedores"] == 3
    assert liberados["por_natureza"] == {"2062": 2, "2143": 1}
    assert liberados["por_quadro_de_socios"] == {"2 sócio(s), tipo 2": 1, "3+ sócio(s), tipo 2": 1, "sem quadro": 1}
    assert liberados["por_razao_social"] == {"com palavra de ramo ou de empresa": 2,
                                             "sem palavra de ramo ou de empresa": 1}
    # B ("Industria Exemplo S.A.") já era visível pela razão social e traz INDUSTRIA.
    assert liberados["visiveis_pelas_duas_regras_por_razao_social"] == {"com palavra de ramo ou de empresa": 1}


# --- Regra do nome exibido (decisão de 28/11/2026) ---

def _visiveis_e_registros():
    lidos = _registros()
    fornecedores = m16.agrupar_fornecedores(lidos["registros"])
    _, classe_de = m16.medir(lidos, fornecedores, NATUREZA, OPCAO_MEI, SOCIOS, REPETIDOS)
    return lidos, fornecedores, m16._visiveis(classe_de, fornecedores)


@pytest.mark.parametrize("do_cadastro,marca", [
    ({"22333444": "INDUSTRIA EXEMPLO SOCIEDADE ANONIMA"}, {
        "mascarado": False, "sinal_no_cadastro": False, "sem_nome_na_compra": False,
        "ressalva": False, "igual_a_um_da_compra": False}),
    ({"22333444": "Indústria Exemplo S/A"}, {
        "mascarado": False, "sinal_no_cadastro": False, "sem_nome_na_compra": False,
        "ressalva": False, "igual_a_um_da_compra": True}),
    ({}, {
        "mascarado": False, "sinal_no_cadastro": False, "sem_nome_na_compra": False,
        "ressalva": True, "igual_a_um_da_compra": False}),
    ({"22333444": "22.333.444 FULANA DE EXEMPLO"}, {
        "mascarado": True, "sinal_no_cadastro": True, "sem_nome_na_compra": False,
        "ressalva": False, "igual_a_um_da_compra": False}),
])
def test_marcar_nomes_so_para_quem_tem_mais_de_uma_razao_social(do_cadastro, marca):
    lidos, _, visiveis = _visiveis_e_registros()
    assert [dados["documento"] for dados in visiveis.values()] == [B]
    marcas = m16.marcar_nomes(visiveis, lidos["registros"], do_cadastro)
    assert marcas == {B: marca}
    assert not any(nome in json.dumps(marcas) for nome in NOMES + list(do_cadastro.values()))


def test_regra_do_nome_mascara_quando_a_razao_social_do_cadastro_tem_sinal():
    lidos, fornecedores, _ = _visiveis_e_registros()
    marcas = {B: {"mascarado": True, "sinal_no_cadastro": True, "sem_nome_na_compra": False,
                  "ressalva": False, "igual_a_um_da_compra": False}}
    medido, classe_de = m16.medir(lidos, fornecedores, NATUREZA, OPCAO_MEI, SOCIOS, REPETIDOS, nomes_do_cadastro=marcas)
    assert medido["fornecedores"]["visiveis"] == 0
    assert medido["fornecedores"]["por_grupo_do_motivo"][m16.PELA_RAZAO_SOCIAL_DO_CADASTRO] == {
        "fornecedores": 1, "registros": 30}
    assert classe_de[B] == p.PESSOA_JURIDICA  # a classe devolvida é a de antes da regra do nome
    assert medido["nome_exibido"] | {"regra": None} == {
        "regra": None, "aplicada": True, "exibidos_mascarados_pela_razao_social_do_cadastro": 1,
        "exibidos_sem_razao_social_na_compra": 0,
        "com_mais_de_uma_razao_social": {
            "visiveis_antes_da_regra_do_nome": 1, "nome_do_cadastro": 0,
            "nome_da_compra_mais_recente_por_falta_no_cadastro": 0, "mascarados_pela_razao_social_do_cadastro": 1,
            "nome_do_cadastro_igual_a_um_da_compra": 0}}
    # A contagem de mais de uma razão social diz que é de antes da regra do nome.
    assert medido["razao_social"]["fornecedores_com_mais_de_uma_razao_social"]["visiveis_antes_da_regra_do_nome"] == 1


def test_regra_do_nome_vale_para_quem_tem_uma_razao_social_so():
    f1 = cnpj("771112220001")
    lidos = m16.juntar_registros([("teste", [_registro(1, f1, "SUPERMERCADO EXEMPLO LTDA")])])
    fornecedores = m16.agrupar_fornecedores(lidos["registros"])
    natureza, socios = {"77111222": "2062"}, {"77111222": [2, "2"]}
    _, classe_de = m16.medir(lidos, fornecedores, natureza, {}, socios)
    visiveis = m16._visiveis(classe_de, fornecedores)
    marcas = m16.marcar_nomes(visiveis, lidos["registros"], {"77111222": "77.111.222 FULANA DE EXEMPLO"})
    assert marcas == {f1: {"mascarado": True, "sinal_no_cadastro": True, "sem_nome_na_compra": False,
                           "ressalva": False, "igual_a_um_da_compra": False}}
    medido, _ = m16.medir(lidos, fornecedores, natureza, {}, socios, nomes_do_cadastro=marcas)
    assert medido["fornecedores"]["por_classe"] == {p.MEI: 1}
    assert medido["nome_exibido"]["exibidos_mascarados_pela_razao_social_do_cadastro"] == 1
    assert medido["nome_exibido"]["exibidos_sem_razao_social_na_compra"] == 0
    assert medido["nome_exibido"]["com_mais_de_uma_razao_social"]["visiveis_antes_da_regra_do_nome"] == 0


def test_compra_sem_razao_social_nao_vira_mei_sem_sinal_no_cadastro():
    f1, f2 = cnpj("771112220001"), cnpj("772223330001")
    registros = [_registro(1, f1, "  "), _registro(2, f2, "")]
    lidos = m16.juntar_registros([("teste", registros)])
    fornecedores = m16.agrupar_fornecedores(lidos["registros"])
    natureza = {"77111222": "2062", "77222333": "2062"}
    socios = {"77111222": [2, "2"], "77222333": [2, "2"]}
    _, classe_de = m16.medir(lidos, fornecedores, natureza, {}, socios)
    visiveis = m16._visiveis(classe_de, fornecedores)
    marcas = m16.marcar_nomes(visiveis, lidos["registros"], {
        "77111222": "EMPRESA EXEMPLO LTDA",
        "77222333": "77.222.333 FULANA DE EXEMPLO",
    })
    assert marcas[f1] == {"mascarado": True, "sinal_no_cadastro": False, "sem_nome_na_compra": True,
                          "ressalva": False, "igual_a_um_da_compra": False}
    assert marcas[f2] == {"mascarado": True, "sinal_no_cadastro": True, "sem_nome_na_compra": True,
                          "ressalva": False, "igual_a_um_da_compra": False}
    medido, _ = m16.medir(lidos, fornecedores, natureza, {}, socios, nomes_do_cadastro=marcas)
    assert medido["fornecedores"]["por_classe"] == {p.SEM_CONFIRMACAO: 1, p.MEI: 1}
    assert medido["fornecedores"]["por_grupo_do_motivo"] == {
        m16.PELA_RAZAO_SOCIAL_DO_CADASTRO: {"fornecedores": 1, "registros": 1},
        m16.SEM_RAZAO_SOCIAL_NA_COMPRA: {"fornecedores": 1, "registros": 1},
    }
    assert medido["nome_exibido"]["exibidos_mascarados_pela_razao_social_do_cadastro"] == 1
    assert medido["nome_exibido"]["exibidos_sem_razao_social_na_compra"] == 1


def test_regra_do_nome_para_sem_a_marca_do_passo_nomes():
    lidos, fornecedores, _ = _visiveis_e_registros()
    with pytest.raises(m16.MedicaoInterrompida, match="sem marca do passo 'nomes'"):
        m16.medir(lidos, fornecedores, NATUREZA, OPCAO_MEI, SOCIOS, REPETIDOS, nomes_do_cadastro={})


def test_respostas_do_cache_que_nenhuma_consulta_le(tmp_path):
    def transporte(url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        return 200, {}, json.dumps({"resultado": [_registro(1, "a", "b"), _registro(2, "a", "b")]}).encode("utf-8")

    sonda = Medicao(_coletor(tmp_path, transporte))
    sonda.json(m16.PRECO_MATERIAL, {"tipo": "x", "codigo": 1})  # resposta guardada por outra consulta
    m = m16.MedicaoAnotada(_coletor(tmp_path, transporte))
    m.json(m16.PRECO_MATERIAL, {"tipo": "codigoPdm", "codigo": 2})
    assert m16.respostas_fora_das_medicoes(m) == {"respostas_por_status": {"200": 1}, "linhas_nas_respostas_200": 2}
    assert m16.respostas_fora_das_medicoes(sonda) is None


@pytest.mark.parametrize("nomes,natureza,socios", [
    (["33.444.555 FULANA DE EXEMPLO", "FULANA DE EXEMPLO LTDA"], "2062", [2, "misto"]),
    (["FULANA DE EXEMPLO ME", "FULANA DE EXEMPLO 00011122233"], "2062", [3, "2"]),
    (["EXEMPLO S.A.", "33444555 FULANA DE EXEMPLO", "EXEMPLO SA"], "2054", None),
])
def test_sinal_em_uma_razao_social_mascara_o_fornecedor_em_todos_os_registros(nomes, natureza, socios):
    registros = [_registro(i, C, nome) for i, nome in enumerate(nomes * 2, 1)]
    lidos = m16.juntar_registros([("teste", registros)])
    medido, _ = m16.medir(lidos, m16.agrupar_fornecedores(lidos["registros"]), {"33444555": natureza}, {},
                          {"33444555": socios} if socios else {})
    assert medido["fornecedores"]["por_classe"] == {p.MEI: 1}
    assert medido["registros_de_preco"]["com_fornecedor_mascarado"] == len(registros)
    assert medido["razao_social"]["fornecedores_com_mais_de_uma_razao_social"][
        "com_sinal_em_uma_razao_social_e_nao_em_outra"] == 1


def test_medicao_para_se_o_sinal_numa_razao_social_deixar_o_fornecedor_visivel(monkeypatch):
    lidos = m16.juntar_registros([("teste", [_registro(1, C, NOMES[3]), _registro(2, C, NOMES[4])])])
    monkeypatch.setattr(m16.m15, "_classe_final", lambda *a: (p.PESSOA_JURIDICA, "x", p.PESSOA_JURIDICA, "x"))
    with pytest.raises(m16.MedicaoInterrompida, match="ficou visível"):
        m16.medir(lidos, m16.agrupar_fornecedores(lidos["registros"]), NATUREZA, OPCAO_MEI, SOCIOS)


def test_fora_da_base_por_ano_usa_o_ano_mais_recente_com_data():
    _, _, medido, _ = _medir()
    fora = medido["fora_da_base_por_ano_da_compra"]
    assert fora["registros"]["2022"] == {"fora_da_base": 1, "com_cnpj_valido": 2}
    assert fora["registros"]["sem data"] == {"fora_da_base": 1, "com_cnpj_valido": 1}
    assert fora["fornecedores_pelo_ano_da_compra_mais_recente"] == {"2022": 1}


def test_classes_do_cadastro_batem_com_a_medicao():
    _, fornecedores, _, classe_de = _medir()
    cadastro = m16.classes_do_cadastro(fornecedores, NATUREZA, OPCAO_MEI, SOCIOS, REPETIDOS)
    com_cnpj = Counter(classe_de[d] for d, dados in fornecedores.items() if dados["forma"] in m16.FORMAS_DE_CNPJ)
    assert cadastro["por_classe"] == m16._ordenado(com_cnpj)
    assert (cadastro["fora_da_base"], cadastro["repetidos_em_empresas_na_amostra"]) == (1, 1)
    assert "natureza_da_fonte_contra_a_do_cadastro" not in cadastro


def test_resultado_agregado_nao_traz_documento_raiz_nem_nome():
    _, fornecedores, medido, _ = _medir()
    texto = json.dumps(medido, ensure_ascii=False)
    for documento in (A, B, C, D, E, I, CPF_FICTICIO):
        assert documento not in texto and documento[:8] not in texto
    assert not any(nome in texto for nome in NOMES)
    m16.conferir_sem_identificadores(texto, fornecedores)  # não para


@pytest.mark.parametrize("vazamento", [
    A, C[:8], CPF_FICTICIO, NOMES[3], NOMES[7], NOMES[7].lower(), NOMES[1].upper(),
    *sorted(m16.formas_escritas(D, m16.CNPJ_NUMERICO)), *sorted(m16.formas_escritas(CPF_FICTICIO, m16.CPF)),
])
def test_conferir_sem_identificadores_para_no_vazamento(vazamento):
    _, fornecedores, medido, _ = _medir()
    texto = json.dumps({**medido, "x": f"antes {vazamento} depois"}, ensure_ascii=False)
    with pytest.raises(m16.MedicaoInterrompida, match="nada foi gravado") as erro:
        m16.conferir_sem_identificadores(texto, fornecedores)
    assert vazamento not in str(erro.value)


@pytest.mark.parametrize("ensure_ascii", [False, True])
@pytest.mark.parametrize("nome", ['EMPRESA "EXEMPLO" LTDA', "EMPRESA \\ EXEMPLO LTDA", "COMÉRCIO DE AÇÚCAR FICTÍCIO",
                                  "EMPRESA\tEXEMPLO LTDA"], ids=["aspas", "barra-invertida", "acento", "tabulacao"])
@pytest.mark.parametrize("montar", [
    lambda texto: {"x": [{"y": texto}]}, lambda texto: {"x": {texto: 1}}, lambda texto: [f"antes {texto.lower()} depois"],
], ids=["valor", "chave", "no-meio-em-minuscula"])
def test_conferir_acha_o_nome_que_o_json_escreve_com_escape(nome, montar, ensure_ascii):
    fornecedores = m16.agrupar_fornecedores({1: _registro(1, A, nome)})
    with pytest.raises(m16.MedicaoInterrompida, match="nada foi gravado") as erro:
        m16.conferir_sem_identificadores(json.dumps(montar(nome), ensure_ascii=ensure_ascii), fornecedores)
    assert "EXEMPLO" not in str(erro.value) and "FICT" not in str(erro.value)


def test_conferir_acha_o_documento_gravado_como_numero():
    fornecedores = m16.agrupar_fornecedores({1: _registro(1, A, "EMPRESA EXEMPLO LTDA")})
    with pytest.raises(m16.MedicaoInterrompida, match="nada foi gravado"):
        m16.conferir_sem_identificadores(json.dumps({"x": int(A)}), fornecedores)


def test_conferir_nao_junta_pedacos_de_valores_vizinhos():
    fornecedores = m16.agrupar_fornecedores({1: _registro(1, A, 'EMPRESA "EXEMPLO" LTDA')})
    m16.conferir_sem_identificadores(json.dumps({"x": ['EMPRESA "', 'EXEMPLO" LTDA'], "y": [None, True, 1.5]}), fornecedores)


def test_formas_escritas_do_cnpj_e_do_cpf():
    raiz = f"{D[:2]}.{D[2:5]}.{D[5:8]}"
    assert m16.formas_escritas(D, m16.CNPJ_NUMERICO) == {D, D[:8], raiz, f"{raiz}/{D[8:12]}-{D[12:]}"}
    assert len(m16.formas_escritas(CPF_FICTICIO, m16.CPF)) == 2
    assert m16.formas_escritas("ESTRANGEIRO", m16.OUTRO) == {"ESTRANGEIRO"}


# --- Leitura dos registros, com rede falsa ---

def _coletor(tmp_path, transporte):
    return Coletor(pasta_cache=tmp_path, transporte=transporte, transporte_em_fluxo=m16._sem_rede,
                   dormir=lambda segundos: None)


def _listas(monkeypatch, tmp_path):
    (tmp_path / "m05.json").write_text(json.dumps({
        "codigos_da_prova": [{"codigo": 1}], "codigos_sorteados": {"codigos": [{"codigo": 2}]},
        "materiais_variados_por_pdm": [{"pdm": 30}, {"termo": "SEM PDM", "pdm": None}]}), encoding="utf-8")
    (tmp_path / "m06.json").write_text(json.dumps({"pdms": [{"pdm": 40, "status": 200}, {"pdm": 41, "status": 400}]}),
                                       encoding="utf-8")
    monkeypatch.setattr(m16, "M05", tmp_path / "m05.json")
    monkeypatch.setattr(m16, "M06", tmp_path / "m06.json")


def test_ler_registros_le_as_listas_das_medicoes_5_e_6(monkeypatch, tmp_path):
    _listas(monkeypatch, tmp_path)
    pedidos = []

    def transporte(url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        pedidos.append(url)
        codigo = int(url.split("codigo=")[1].split("&")[0])
        registros = {1: [_registro(1, "a", "b"), _registro(2, "a", "b")], 2: [_registro(2, "a", "b")],
                     30: [_registro(3, "a", "b")], 40: [_registro(4, "a", "b")]}[codigo]
        return 200, {}, json.dumps({"resultado": registros, "totalPaginas": 1, "totalRegistros": 1}).encode("utf-8")

    lidos = m16.ler_registros(Medicao(_coletor(tmp_path, transporte)))
    assert len(pedidos) == 4 and all("tamanhoPagina=10" in u for u in pedidos if "codigo=40" in u)
    assert set(lidos["registros"]) == {1, 2, 3, 4} and lidos["linhas"] == 5
    assert lidos["por_origem"]["medição 6: PDMs sorteados, 10 primeiros registros"]["codigos_ou_pdms"] == 1


def test_ler_registros_sem_cache_para_sem_ir_a_rede(monkeypatch, tmp_path):
    _listas(monkeypatch, tmp_path)
    with pytest.raises(m16.MedicaoInterrompida, match="cache"):
        m16.ler_registros(Medicao(_coletor(tmp_path, m16._sem_rede)))


# --- Passos com pastas temporárias ---

def _pastas(monkeypatch, tmp_path, interesse_dos_socios=None):
    lidos = _registros(origem="medição 5: teste")
    lidos["medicao"] = Medicao(_coletor(tmp_path, m16._sem_rede))
    registro_de_e, = (r for r in lidos["registros"].values() if r["niFornecedor"] == E)
    registro_de_e["dataCompra"] = "01/03/2025"  # fora do formato da fonte
    registro_de_d = next(r for r in lidos["registros"].values() if r["niFornecedor"] == D)
    registro_de_e["idCompraItem"] = registro_de_d["idCompraItem"]  # mesmo item, dois fornecedores
    fornecedores = m16.agrupar_fornecedores(lidos["registros"])
    basicos = sorted(m16.interesse(fornecedores))
    monkeypatch.setattr(m16, "ler_registros", lambda m=None: lidos)
    monkeypatch.setattr(m16, "CONFERENCIA", tmp_path / "precos_conferencia.json")
    monkeypatch.setattr(m16, "SOCIOS", tmp_path / "precos_socios.json")
    monkeypatch.setattr(m16.m15, "MANIFESTO", tmp_path / "manifesto.json")
    (tmp_path / "manifesto.json").write_text(json.dumps({"mes": "2026-11", "arquivos": {
        "Empresas0.zip": {"baixado_em": "2026-11-28T03:00:00Z"}}}), encoding="utf-8")
    (tmp_path / "precos_conferencia.json").write_text(json.dumps({
        "interesse": basicos, "natureza": NATUREZA, "opcao_mei": OPCAO_MEI, "basicos_repetidos_em_empresas": sorted(REPETIDOS),
        "segundos": 1.0, "memoria": {"pico_mib": 1.0, "atual_mib": 1.0},
        "conferido_contra_a_medicao_15": {"linhas_de_empresas": True}}), encoding="utf-8")
    (tmp_path / "precos_socios.json").write_text(json.dumps({
        "interesse": interesse_dos_socios if interesse_dos_socios is not None else basicos, "contagem": SOCIOS,
        "requisicoes_a_receita": 10, "segundos": 2.0, "memoria_antes": {}, "memoria_depois": {},
        "arquivos": [{"lido_em": "2026-11-28T04:00:00Z"}]}), encoding="utf-8")
    monkeypatch.setattr(m16, "NOMES", tmp_path / "precos_nomes.json")
    (tmp_path / "precos_nomes.json").write_text(json.dumps({
        "interesse": ["22333444"], "segundos": 3.0, "memoria": {"pico_mib": 1.0},
        "marcas": {B: {"mascarado": False, "ressalva": False, "igual_a_um_da_compra": True}},
        "todos_os_exibidos": {"sem_razao_social_no_cadastro": 0, "com_sinal_na_razao_social_do_cadastro": 0}}),
        encoding="utf-8")
    return fornecedores


def test_resultado_para_se_os_fornecedores_mudaram_entre_os_passos(monkeypatch, tmp_path):
    _pastas(monkeypatch, tmp_path, interesse_dos_socios=["11222333"])
    monkeypatch.setattr(m16, "gravar", lambda *a, **k: pytest.fail("gravou"))
    with pytest.raises(m16.MedicaoInterrompida, match="mudaram entre os passos"):
        m16.resultado()


def test_resultado_grava_so_agregados(monkeypatch, tmp_path):
    fornecedores = _pastas(monkeypatch, tmp_path)
    gravados = []
    monkeypatch.setattr(m16, "gravar", lambda nome, script, medicao, conteudo: gravados.append(conteudo))
    m16.resultado()
    conteudo, = gravados
    assert conteudo["fornecedores"]["visiveis"] == 1 and conteudo["requisicoes"]["receita_nesta_medicao"] == 10
    assert conteudo["cnpj_pelo_cadastro"]["por_natureza"]["2062"]["descricao"]
    texto = json.dumps(conteudo, ensure_ascii=False)
    for dados in fornecedores.values():
        documento = dados["documento"]
        assert documento in m16.MARCADORES or (documento not in texto and documento[:8] not in texto)
        assert not any(nome in texto for nome in dados["nomes"])
    # Data fora do formato conta como sem data nas duas contagens.
    sem_data = sum(conteudo["registros_de_preco"]["por_ano_da_compra"].get("sem data", {}).values())
    assert conteudo["registros_lidos"]["data_da_compra"]["sem_data"] == sem_data == 2
    assert conteudo["registros_lidos"]["data_da_compra"]["mais_antiga"] == "2022-01-05"
    assert conteudo["registros_lidos"]["respostas_no_cache_que_nenhuma_medicao_le"] is None
    assert conteudo["registros_lidos"]["chave_idCompraItem_na_medicao_11"]["registros_que_a_medicao_11_deixa_de_fora"] == 1
    assert conteudo["nome_exibido"]["com_mais_de_uma_razao_social"]["nome_do_cadastro"] == 1
    assert conteudo["nome_exibido"]["todos_os_exibidos_antes_da_regra_do_nome"]["cnpjs_basicos"] == 1


def test_resultado_para_se_os_exibidos_mudaram_depois_do_passo_nomes(monkeypatch, tmp_path):
    _pastas(monkeypatch, tmp_path)
    nomes = json.loads((tmp_path / "precos_nomes.json").read_text(encoding="utf-8"))
    (tmp_path / "precos_nomes.json").write_text(json.dumps({**nomes, "interesse": ["11222333"]}), encoding="utf-8")
    monkeypatch.setattr(m16, "gravar", lambda *a, **k: pytest.fail("gravou"))
    with pytest.raises(m16.MedicaoInterrompida, match="rode 'nomes' de novo"):
        m16.resultado()


def test_passo_nomes_grava_marcas_sem_razao_social(monkeypatch, tmp_path):
    _pastas(monkeypatch, tmp_path)
    (tmp_path / "precos_nomes.json").unlink()
    monkeypatch.setattr(m16.m15, "_arquivos_do_grupo", lambda manifesto, grupo: [
        {"nome": "Empresas0.zip", "sha256": "a"}, {"nome": "Empresas1.zip", "sha256": "b"}])
    monkeypatch.setattr(m16.m15, "_caminho_do_registro", lambda registro: tmp_path / registro["nome"])
    monkeypatch.setattr(m16.m15, "ler_conferido", lambda caminho, sha, leitor: leitor(iter(())))
    pedidos = []

    def razoes(blocos, basicos, nome):
        pedidos.append(basicos)
        return {"22333444": "INDUSTRIA EXEMPLO SOCIEDADE ANONIMA"} if nome == "Empresas1.zip" else {}

    monkeypatch.setattr(m16, "razoes_sociais", razoes)
    m16.nomes()
    assert pedidos == [frozenset({"22333444"})] * 2  # só os exibidos
    gravado = (tmp_path / "precos_nomes.json").read_text(encoding="utf-8")
    assert json.loads(gravado)["marcas"] == {B: {
        "mascarado": False, "sinal_no_cadastro": False, "sem_nome_na_compra": False,
        "ressalva": False, "igual_a_um_da_compra": False}}
    assert "INDUSTRIA" not in gravado.upper() and not any(nome.upper() in gravado.upper() for nome in NOMES)


def test_passo_nomes_para_se_o_cnpj_aparece_em_dois_arquivos(monkeypatch, tmp_path):
    _pastas(monkeypatch, tmp_path)
    monkeypatch.setattr(m16.m15, "_arquivos_do_grupo", lambda manifesto, grupo: [
        {"nome": "Empresas0.zip", "sha256": "a"}, {"nome": "Empresas1.zip", "sha256": "b"}])
    monkeypatch.setattr(m16.m15, "_caminho_do_registro", lambda registro: tmp_path / registro["nome"])
    monkeypatch.setattr(m16.m15, "ler_conferido", lambda caminho, sha, leitor: leitor(iter(())))
    monkeypatch.setattr(m16, "razoes_sociais", lambda blocos, basicos, nome: {"22333444": "EXEMPLO S.A."})
    with pytest.raises(m16.MedicaoInterrompida, match="dois arquivos de Empresas"):
        m16.nomes()


def _conferir(monkeypatch, tmp_path, linhas_de_empresas=71):
    fornecedores = _pastas(monkeypatch, tmp_path)
    (tmp_path / "precos_conferencia.json").unlink()
    (tmp_path / "m15.json").write_text(json.dumps({"leiaute": {
        "Empresas": {"linhas": 71, "cnpjs_basicos_repetidos": 1}, "Simples": {"linhas": 51}}}), encoding="utf-8")
    monkeypatch.setattr(m16, "M15", tmp_path / "m15.json")
    pedidos = []

    def ler_grupo(manifesto, grupo, leitor, interesse, vistos):
        pedidos.append((grupo, interesse))
        if grupo == "Empresas":
            vistos.basicos_repetidos.add("55666777")
            return {"perfil": {"linhas": linhas_de_empresas}, "cnpjs_basicos_repetidos": 1, "valores": NATUREZA,
                    "arquivos": [{"nome": "Empresas0.zip", "segundos": 1.0, "sha256_confere": True}]}
        return {"perfil": {"linhas": 51}, "cnpjs_basicos_repetidos": 0, "valores": OPCAO_MEI,
                "arquivos": [{"nome": "Simples.zip", "segundos": 1.0, "sha256_confere": True}]}

    monkeypatch.setattr(m16.m15, "_ler_grupo", ler_grupo)
    return fornecedores, pedidos


def test_conferir_grava_natureza_mei_e_repetidos_dos_fornecedores(monkeypatch, tmp_path):
    fornecedores, pedidos = _conferir(monkeypatch, tmp_path)
    m16.conferir()
    assert [grupo for grupo, _ in pedidos] == ["Empresas", "Simples"]
    assert all(interesse == m16.interesse(fornecedores) for _, interesse in pedidos)
    gravado = json.loads((tmp_path / "precos_conferencia.json").read_text(encoding="utf-8"))
    assert gravado["interesse"] == sorted(m16.interesse(fornecedores))
    assert (gravado["natureza"], gravado["opcao_mei"]) == (NATUREZA, OPCAO_MEI)
    assert gravado["basicos_repetidos_em_empresas"] == ["55666777"]
    assert all(gravado["conferido_contra_a_medicao_15"].values())


def test_conferir_para_se_os_arquivos_nao_batem_com_a_medicao_15(monkeypatch, tmp_path):
    _conferir(monkeypatch, tmp_path, linhas_de_empresas=70)
    with pytest.raises(m16.MedicaoInterrompida, match="não batem com a medição 15"):
        m16.conferir()
    assert not (tmp_path / "precos_conferencia.json").exists()


def test_socios_le_o_interesse_dos_precos_e_grava_fora_do_git(monkeypatch, tmp_path):
    fornecedores = _pastas(monkeypatch, tmp_path)
    (tmp_path / "manifesto.json").write_text(json.dumps({"mes": "2026-11", "arquivos": {}}), encoding="utf-8")
    pedidos = []
    monkeypatch.setattr(m16.m15, "ler_socios", lambda manifesto, interesse: pedidos.append(interesse) or {
        "segundos": 1.0, "contagem": {}, "requisicoes_a_receita": 10})
    m16.socios()
    assert pedidos == [frozenset(m16.interesse(fornecedores))]
    gravado = json.loads((tmp_path / "precos_socios.json").read_text(encoding="utf-8"))
    assert gravado["interesse"] == sorted(m16.interesse(fornecedores)) and gravado["requisicoes_a_receita"] == 10
    assert m16.SOCIOS.parent == tmp_path and m16.m15.PASTA_DO_MES.parts[-3:] == ("dados", "cnpj", "2026-11")


def test_passo_desconhecido_nao_roda_nada(capsys):
    assert m16.main(["tudo"]) == 2 and m16.main([]) == 2
    assert "conferir|socios|nomes|resultado" in capsys.readouterr().err
