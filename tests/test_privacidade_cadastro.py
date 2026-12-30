"""Mascaramento pelo cruzamento com a base do CNPJ (decisão de 27/11/2026). Registros fictícios."""
import json
from pathlib import Path

import pytest

from investigacao import privacidade as p
from investigacao.documento import digitos_verificadores_cnpj
from investigacao.privacidade import Cadastro

CNPJ = "11222333000181"
NOME = "FULANA DE EXEMPLO"
MASCARADO = {"documento": None, "nome": None}
M14 = Path(__file__).resolve().parent.parent / "investigacao" / "resultados" / "m14_arquivos_do_cnpj.json"


def classe(cadastro):
    publico = p.fornecedor_publico(CNPJ, NOME, cadastro=cadastro)
    if publico["classe"] != p.PESSOA_JURIDICA:
        assert {k: publico[k] for k in MASCARADO} == MASCARADO
    return publico["classe"]


@pytest.mark.parametrize("codigo,esperada", [
    ("2135", p.MEI),         # Empresário (Individual)
    ("2305", p.UMA_PESSOA),  # Empresa Individual de Responsabilidade Limitada (de Natureza Empresária)
    ("2313", p.UMA_PESSOA),  # Empresa Individual de Responsabilidade Limitada (de Natureza Simples)
    ("2321", p.UMA_PESSOA),  # Sociedade Unipessoal de Advocacia
    ("4014", p.UMA_PESSOA),  # Empresa Individual Imobiliária
    ("4090", p.UMA_PESSOA),  # Candidato a Cargo Político Eletivo
    ("4120", p.UMA_PESSOA),  # Produtor Rural (Pessoa Física)
    ("0000", p.SEM_CONFIRMACAO),  # Natureza Jurídica não informada
    ("8885", p.SEM_CONFIRMACAO),  # Natureza Jurídica não informada
])
def test_natureza_de_uma_pessoa_ou_nao_informada_e_mascarada(codigo, esperada):
    assert classe(Cadastro(natureza=codigo)) == esperada
    # Mesmo com quadro de vários sócios, e também quando a natureza vem da fonte, sem cruzamento.
    assert classe(Cadastro(natureza=codigo, socios=(3, "misto"))) == esperada
    assert p.classificar_fornecedor(CNPJ, NOME, natureza_juridica=codigo) == esperada


@pytest.mark.parametrize("codigo", ["2135", "2062", "2054", "3999"])
def test_opcao_pelo_mei_e_mascarada_qualquer_que_seja_a_natureza(codigo):
    assert classe(Cadastro(natureza=codigo, mei=True, socios=(2, "1"))) == p.MEI


def test_cnpj_fora_da_base_e_mascarado():
    assert classe(p.FORA_DA_BASE) == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("codigo", ["2062", "2240"])
@pytest.mark.parametrize("socios,esperada", [
    (None, p.SEM_CONFIRMACAO),       # sem quadro de sócios
    ((1, "2"), p.UMA_PESSOA),        # um sócio só, pessoa física
    ((1, "3"), p.UMA_PESSOA),        # um sócio só, estrangeiro
    ((1, "1"), p.PESSOA_JURIDICA),   # um sócio só, pessoa jurídica
    ((2, "2"), p.PESSOA_JURIDICA),
    ((3, "misto"), p.PESSOA_JURIDICA),
])
def test_sociedade_limitada_depende_do_quadro_de_socios(codigo, socios, esperada):
    assert classe(Cadastro(natureza=codigo, socios=socios)) == esperada


@pytest.mark.parametrize("codigo", ["2062", "2240"])
@pytest.mark.parametrize("socios", [
    (0, ""), (0, "nenhum"),          # nenhum sócio
    (1, 2), (1, "x"), (2, 1),         # tipo fora de "1", "2", "3" e "misto", ou em número
    (2, "indeterminado"),             # qualificação fora da tabela
    (True, "1"), ("1", "1"), (-1, "1"), (1.0, "1"),  # quantidade que não é inteiro positivo
    (1,), (1, "1", 1), "12", 7,       # fora da forma (número, tipo)
])
def test_quadro_de_socios_inesperado_fica_mascarado(codigo, socios):
    assert classe(Cadastro(natureza=codigo, socios=socios)) == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("tipo", ["2", "3", "misto"])
def test_um_socio_so_mascara_qualquer_tipo_que_nao_seja_pessoa_juridica(tipo):
    assert classe(Cadastro(natureza="2062", socios=(1, tipo))) == p.UMA_PESSOA


def test_limitada_sem_cruzamento_fica_mascarada():
    assert p.classificar_fornecedor(CNPJ, "MERCADO EXEMPLO LTDA", natureza_juridica="2062") == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("codigo", ["2054", "2046", "2143", "1031", "3999", "2232"])
def test_outras_naturezas_conhecidas_sao_exibidas(codigo):
    publico = p.fornecedor_publico(CNPJ, "EXEMPLO S.A.", cadastro=Cadastro(natureza=codigo))
    assert publico == {"classe": p.PESSOA_JURIDICA, "documento": CNPJ, "nome": "EXEMPLO S.A."}


@pytest.mark.parametrize("codigo", ["9999", "21", "", "abcd"])
def test_natureza_fora_da_tabela_e_mascarada(codigo):
    assert classe(Cadastro(natureza=codigo)) == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("natureza,fora", [
    ("9999", True), ("21", True), ("abcd", True), ("２０６２", True), (9999, True), (62, True),
    # Sinal, ponto decimal e pontuação solta não podem virar um código da tabela.
    (-2054, True), (205.4, True), (2054.0, True), ("20.54", True), ("-2054", True), ("2-054", True),
    ("-", True), ("...", True), (True, True),
    ("2062", False), ("206-2", False), (" 2054 ", False), (2135, False), ("0000", False),
    (0, False),                                 # inteiro 0 é "0000", natureza não informada da tabela
    ("", False), ("  ", False), (None, False),  # ausente, contada à parte
])
def test_contagem_de_natureza_fora_da_tabela(natureza, fora):
    assert p.natureza_fora_da_tabela(natureza) is fora
    if fora:
        # Tudo o que a contagem acusa é de fato mascarado.
        assert p.classificar_fornecedor(CNPJ, NOME, natureza_juridica=natureza) == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("codigo,esperada", [("213-5", p.MEI), ("230-5", p.UMA_PESSOA), ("206-2", p.SEM_CONFIRMACAO)])
def test_natureza_com_digito_separado_e_reconhecida(codigo, esperada):
    assert p.classificar_fornecedor(CNPJ, NOME, natureza_juridica=codigo) == esperada


def test_documento_de_pessoa_fisica_vence_o_cadastro():
    publico = p.fornecedor_publico("00011122233", NOME, cadastro=Cadastro(natureza="2054"))
    assert publico == {"classe": p.PESSOA_FISICA, **MASCARADO}


def test_agregacao_tem_linha_para_cnpj_de_uma_pessoa():
    registros = [p.fornecedor_publico(CNPJ, NOME, cadastro=Cadastro(natureza="2305")),
                 p.fornecedor_publico(CNPJ, NOME, cadastro=Cadastro(natureza="2062", socios=(1, "2")))]
    linhas = p.agregar_fornecedores(registros)
    assert [linha["nome"] for linha in linhas] == ["CNPJ de uma pessoa (2)"]
    assert "FULANA" not in str(linhas) and CNPJ not in str(linhas)


def test_listas_de_codigos_batem_com_a_tabela_da_receita():
    """As constantes saem da tabela lida pela medição 14 em 26/11/2026."""
    tabela = {n["codigo"]: n["descricao"] for n in json.loads(M14.read_text(encoding="utf-8"))["naturezas_juridicas"]["tabela"]}
    assert set(tabela) == p.NATUREZAS_CONHECIDAS
    uma_pessoa = {n["codigo"] for n in json.loads(M14.read_text(encoding="utf-8"))["naturezas_juridicas"]["uma_pessoa_so"]}
    assert uma_pessoa == p.NATUREZAS_DE_UMA_PESSOA | {p.NATUREZA_EMPRESARIO_INDIVIDUAL}
    assert all("não informada" in tabela[codigo] for codigo in p.NATUREZAS_NAO_INFORMADAS)
    assert all("Limitada" in tabela[codigo] and "Individual" not in tabela[codigo] for codigo in p.LIMITADAS)


@pytest.mark.parametrize("valor,codigo", [
    (0, "0000"), (62, "0062"), (2062, "2062"), ("2062", "2062"), (" 2062 ", "2062"), ("206-2", "2062"),
    (" 206-2 ", "2062"), ("20.62", "20.62"), ("20 62", "20 62"), ("abcd", "abcd"), (True, "True"),
    (-2054, "-2054"), (205.4, "205.4"), ("-", "-"), (None, None), ("", None), ("   ", None),
])
def test_natureza_normalizada_num_lugar_so(valor, codigo):
    assert p.normalizar_natureza(valor) == codigo


def test_natureza_inteiro_zero_e_nao_informada_e_mascara():
    assert p.classificar_fornecedor(CNPJ, "EXEMPLO S.A.", natureza_juridica=0) == p.SEM_CONFIRMACAO
    assert classe(Cadastro(natureza=0)) == p.SEM_CONFIRMACAO
    assert classe(Cadastro(natureza=2054)) == p.PESSOA_JURIDICA


# --- CNPJ alfanumérico (a Receita emite desde 31/07/2026) ---

ALFANUMERICO = "12.ABC.345/01DE-35"  # exemplo publicado pela Receita


@pytest.mark.parametrize("documento", [ALFANUMERICO, "12.abc.345/01de-35", "12ABC34501DE35"])
def test_cnpj_alfanumerico_valido_nao_e_pessoa_fisica(documento):
    publico = p.fornecedor_publico(documento, "EXEMPLO S.A.", cadastro=Cadastro(natureza="2054"))
    assert publico == {"classe": p.PESSOA_JURIDICA, "documento": "12ABC34501DE35", "nome": "EXEMPLO S.A."}


@pytest.mark.parametrize("documento", [
    "12.ABC.345/01DE-36",   # dígito verificador errado
    "abc11222333000181",    # letras a mais não somem
    "11222333000182",       # numérico com dígito verificador errado
    "12ABC34501DE35\n",
    "00.000.000/0000-00",   # zerado: fecha a conta do verificador, mas não é CNPJ
])
def test_documento_que_nao_e_cnpj_valido_fica_mascarado(documento):
    # Decisão de 28/11/2026: não é CNPJ nem CPF, então não é afirmado como pessoa física.
    publico = p.fornecedor_publico(documento, "EXEMPLO S.A.", cadastro=Cadastro(natureza="2054"))
    assert publico == {"classe": p.NAO_RECONHECIDO, "documento": None, "nome": None}


@pytest.mark.parametrize("documento", ["ESTRANGEIRO", "estrangeiro", " Estrangeiro "])
def test_marcador_de_estrangeiro_sai_sem_nome_e_nunca_como_pessoa_fisica(documento):
    publico = p.fornecedor_publico(documento, "EXEMPLO FOREIGN INC", cadastro=Cadastro(natureza="2054"))
    assert publico == {"classe": p.ESTRANGEIRO, "documento": None, "nome": None}


@pytest.mark.parametrize("documento,tipo,classe", [
    ("", None, p.PESSOA_FISICA),                  # sem documento, com nome: como antes
    ("ESTRANGEIRO", "PF", p.PESSOA_FISICA),       # o tipo de pessoa informado vence
    ("EX123456789", "PE", p.ESTRANGEIRO),         # tipoPessoa = PE vira fornecedor estrangeiro
    ("123456789", "pe", p.ESTRANGEIRO),
    ("12345678901", "PE", p.ESTRANGEIRO),         # identificador estrangeiro de 11 dígitos não vira CPF
    ("", "PE", p.ESTRANGEIRO),
    (CNPJ, "PE", p.ESTRANGEIRO),                  # tipo PE sempre mascara, nunca exibe nome
    ("123456789", None, p.NAO_RECONHECIDO),
    ("EX123456789", None, p.NAO_RECONHECIDO),
])
def test_classe_de_quem_nao_tem_cnpj(documento, tipo, classe):
    assert p.classificar_fornecedor(documento, "EXEMPLO FOREIGN INC", tipo_pessoa=tipo) == classe
    publico = p.fornecedor_publico(documento, "EXEMPLO FOREIGN INC", tipo_pessoa=tipo, cadastro=Cadastro(natureza="2054"))
    assert publico == {"classe": classe, "documento": None, "nome": None}


def test_classes_novas_saem_agregadas_sem_nome():
    linhas = p.agregar_fornecedores([p.fornecedor_publico("ESTRANGEIRO", "EXEMPLO FOREIGN INC"),
                                     p.fornecedor_publico("123456789", "OTHER EXAMPLE CORP")])
    assert [linha["nome"] for linha in linhas] == ["fornecedor estrangeiro (1)", "identificador não reconhecido (1)"]
    assert "EXAMPLE" not in str(linhas)


# --- Nome exibido quando a compra traz mais de uma razão social (decisão de 28/11/2026) ---

@pytest.mark.parametrize("pares,cadastro,esperado", [
    ([("2025-01-10", "EXEMPLO S.A.")], "EXEMPLO SOCIEDADE ANONIMA", ("EXEMPLO S.A.", None)),
    ([("2025-01-10", "EXEMPLO S.A."), ("2026-02-01", "EXEMPLO SA")], "EXEMPLO SOCIEDADE ANONIMA",
     ("EXEMPLO SOCIEDADE ANONIMA", None)),
    ([("2025-01-10", "EXEMPLO S.A."), ("2026-02-01", "EXEMPLO SA")], None,
     ("EXEMPLO SA", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    ([("2025-01-10", "EXEMPLO S.A."), ("2026-02-01", "EXEMPLO SA")], "  ",
     ("EXEMPLO SA", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    ([(None, "EXEMPLO SA"), ("2024-05-05", "EXEMPLO S.A.")], None, ("EXEMPLO S.A.", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    ([("2025-01-10", "EXEMPLO B LTDA"), ("2025-01-10", "EXEMPLO A LTDA")], None,
     ("EXEMPLO B LTDA", p.RESSALVA_SEM_NOME_NO_CADASTRO)),  # empate de data: a última em ordem alfabética
    # Data fora de AAAA-MM-DD ou impossível conta como a mais antiga, mesmo que o texto seja "maior".
    ([("2026-02-01", "EXEMPLO NOVA S.A."), ("25/03/2021", "EXEMPLO ANTIGA S.A.")], None,
     ("EXEMPLO NOVA S.A.", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    ([("2026-02-01T10:00:00", "EXEMPLO NOVA S.A."), ("sem data", "EXEMPLO ANTIGA S.A.")], None,
     ("EXEMPLO NOVA S.A.", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    ([("2026-02-01", "EXEMPLO VALIDA S.A."), ("9999-99-99", "EXEMPLO IMPOSSIVEL S.A.")], None,
     ("EXEMPLO VALIDA S.A.", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    ([("2025-03-01", "EXEMPLO VALIDA S.A."), ("2025-02-29", "EXEMPLO BISSEXTO ERRADO S.A.")], None,
     ("EXEMPLO VALIDA S.A.", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    # Compras no mesmo dia desempatam pelo horário ISO válido, sem cair na ordem alfabética.
    ([("2026-02-01T08:00:00", "ZETA S.A."), ("2026-02-01T18:00:00", "ALFA S.A.")], None,
     ("ALFA S.A.", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    ([("2026-02-01T23:59:59", "ZETA S.A."), ("2026-02-02", "ALFA S.A.")], None,
     ("ALFA S.A.", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
    ([("2026-02-01T10:00:00", "EXEMPLO VALIDA S.A."), ("2026-02-01T25:00:00", "ZETA INVALIDA S.A.")], None,
     ("EXEMPLO VALIDA S.A.", p.RESSALVA_SEM_NOME_NO_CADASTRO)),
])
def test_nome_para_exibir(pares, cadastro, esperado):
    assert p.nome_para_exibir(pares, cadastro) == esperado
    assert p.nome_para_exibir(list(reversed(pares)), cadastro) == esperado


@pytest.mark.parametrize("pares,cadastro", [
    ([("2025-01-10", "EXEMPLO LTDA"), ("2026-02-01", "11.222.333 FULANA DE EXEMPLO")], "EXEMPLO LTDA"),
    ([("2025-01-10", "EXEMPLO LTDA"), ("2026-02-01", "EXEMPLO COMERCIO LTDA")], "FULANA DE EXEMPLO 00011122233"),
    ([("2025-01-10", "FULANA DE EXEMPLO 00011122233")], None),
    ([("2025-01-10", "  ")], None),
    # Uma razão social só na compra, mas a do cadastro tem o sinal: mascara do mesmo jeito.
    ([("2025-01-10", "EXEMPLO COMERCIO LTDA")], "11.222.333 FULANA DE EXEMPLO"),
])
def test_nome_para_exibir_mascara_com_sinal_em_qualquer_variante(pares, cadastro):
    assert p.nome_para_exibir(pares, cadastro) == (None, None)


def test_cpf_continua_com_onze_digitos_e_cnpj_numerico_continua_valido():
    assert p.classificar_fornecedor("00011122233", "EXEMPLO S.A.") == p.PESSOA_FISICA
    assert p.fornecedor_publico("11.222.333/0001-81", "EXEMPLO S.A.")["documento"] == CNPJ


# --- Qualquer sinal de uma pessoa só mascara (decisão de 28/11/2026) ---
# Três sinais: o cadastro, a natureza informada na compra e a razão social no formato de firma
# individual. Os nomes são fictícios.

EXIBE = Cadastro(natureza="2062", socios=(2, "2"))       # limitada de dois sócios: o cadastro exibe
UMA_SO = Cadastro(natureza="2062", socios=(1, "2"))      # limitada de um sócio pessoa física
NOME_COMUM = "MERCADO EXEMPLO LTDA"
COM_RAIZ = "11.222.333 FULANA DE EXEMPLO"
COM_CPF = "FULANA DE EXEMPLO 12345678901"


@pytest.mark.parametrize("cadastro,natureza,nome,esperada", [
    # Nenhum sinal: exibe.
    (EXIBE, None, NOME_COMUM, p.PESSOA_JURIDICA),
    # Só o cadastro.
    (UMA_SO, None, NOME_COMUM, p.UMA_PESSOA),
    (Cadastro(natureza="2135"), None, NOME_COMUM, p.MEI),
    # Só a natureza informada na compra.
    (EXIBE, "2135", NOME_COMUM, p.MEI),
    (EXIBE, "2305", NOME_COMUM, p.UMA_PESSOA),
    (EXIBE, "4120", NOME_COMUM, p.UMA_PESSOA),
    # Só a razão social.
    (EXIBE, None, COM_RAIZ, p.MEI),
    (EXIBE, None, COM_CPF, p.MEI),
    (EXIBE, "2062", COM_CPF, p.MEI),
    # Combinados: o cadastro, quando mascara, dá o rótulo; senão, a natureza vem antes do nome.
    (EXIBE, "2135", COM_RAIZ, p.MEI),
    (EXIBE, "2305", COM_CPF, p.UMA_PESSOA),
    (UMA_SO, "2135", NOME_COMUM, p.UMA_PESSOA),
    (UMA_SO, None, COM_CPF, p.UMA_PESSOA),
    (UMA_SO, "2135", COM_RAIZ, p.UMA_PESSOA),
    (Cadastro(natureza="2135", mei=True), "2305", COM_CPF, p.MEI),
])
def test_qualquer_sinal_de_uma_pessoa_mascara(cadastro, natureza, nome, esperada):
    publico = p.fornecedor_publico(CNPJ, nome, natureza_juridica=natureza, cadastro=cadastro)
    assert publico["classe"] == esperada
    if esperada != p.PESSOA_JURIDICA:
        assert publico["nome"] is None and publico["documento"] is None


@pytest.mark.parametrize("natureza", ["2062", "2240", "2054", "0000", "8885", "9999", None, ""])
def test_natureza_que_nao_e_de_uma_pessoa_nao_e_sinal(natureza):
    # Natureza de limitada, não informada ou fora da tabela não mascara o que o cadastro exibe.
    assert p.sinal_de_uma_pessoa(natureza_juridica=natureza) is None
    assert p.classificar_fornecedor(CNPJ, NOME_COMUM, natureza_juridica=natureza, cadastro=EXIBE) == p.PESSOA_JURIDICA


def test_sinal_tambem_vale_sem_cadastro_com_natureza_informada():
    # Natureza que a fonte informa e que exibiria (sociedade anônima), com razão social de firma individual.
    assert p.classificar_fornecedor(CNPJ, "EXEMPLO S.A.", natureza_juridica="2054") == p.PESSOA_JURIDICA
    assert p.classificar_fornecedor(CNPJ, COM_CPF, natureza_juridica="2054") == p.MEI
    # Sem cadastro e sem natureza, a regra da razão social não mudou.
    assert p.classificar_fornecedor(CNPJ, COM_RAIZ) == p.MEI
    assert p.classificar_fornecedor(CNPJ, NOME_COMUM) == p.PESSOA_JURIDICA
    assert p.classificar_fornecedor(CNPJ, NOME) == p.SEM_CONFIRMACAO


# --- CPF e CNPJ escritos na razão social ---
# Firma individual que virou limitada: o cadastro de hoje exibe, e a razão social da compra ainda traz a pessoa.

CNPJ_COM_LETRAS = "12ABC3450001" + digitos_verificadores_cnpj("12ABC3450001")
PONTUADO_COM_LETRAS = f"12.ABC.345/0001-{CNPJ_COM_LETRAS[12:]}"


@pytest.mark.parametrize("nome", [
    "FULANO DE TAL 123456789-09 ME",
    "FULANO DE TAL 123.456.789/09",
    "FULANO DE TAL 123.456.789 - 09",
    "FULANO DE TAL 123.456.789–09",
    "FULANO DE TAL 123.456.789—09",
    "FULANO DE TAL 123.456.789\u201109",           # hífen que não quebra a linha
    "FULANO DE TAL 123. 456. 789-09",
    "FULANO DE TAL 123.456.789" + "-09 EPP",
    "FULANO DE TAL 123.456.789 09 LTDA",
    "FULANO DE TAL 123 456 789 09",
    "FULANO DE TAL 123-456-789-09",
    "FULANO DE TAL 123/456/789/09",
    "FULANO DE TAL 123456.789-09",                 # o ponto que falta já não escondia o CPF do fim
    "FULANO DE TAL 12345678909 ME",
    "FULANO DE TAL (12345678909) LTDA",
    "FULANO DE TAL CPF12345678909ME",
    "FULANO 123.456.789" + "-09 DE TAL",
    "12345678909 FULANO DE TAL",
    "123.456.789" + "-09 FULANO DE TAL",
])
def test_cpf_em_qualquer_posicao_da_razao_social_mascara(nome):
    assert p.sinal_de_uma_pessoa(nome=nome) == p.MEI
    publico = p.fornecedor_publico(CNPJ, nome, natureza_juridica="2062", cadastro=EXIBE)
    assert publico == {"classe": p.MEI, **MASCARADO}
    assert p.nome_para_exibir([("2026-01-01", nome)], NOME_COMUM) == (None, None)


@pytest.mark.parametrize("nome", [
    "11.222.333/0001-81 FULANO DE TAL",
    "11222333000181 FULANO DE TAL",
    "11.222.333/0001-81 - FULANO DE TAL",
    "11.222.333/0001–81 FULANO DE TAL",
    "11 222 333 0001 81 FULANO DE TAL",
    "  11.222.333/0001-81  FULANO DE TAL",
    "11.222.333 FULANO DE TAL",
    "11.222.333-FULANO DE TAL",
    "11222333 FULANO DE TAL",
    f"{CNPJ_COM_LETRAS} FULANO DE TAL",
    f"{CNPJ_COM_LETRAS.lower()} Fulano de Tal",
    f"{PONTUADO_COM_LETRAS} FULANO DE TAL",
    f"{PONTUADO_COM_LETRAS} - FULANO DE TAL",
    "12.ABC.345 FULANO DE TAL",
    "12.abc.345 Fulano de Tal",
])
def test_cnpj_ou_raiz_no_comeco_da_razao_social_mascara(nome):
    assert p.sinal_de_uma_pessoa(nome=nome) == p.MEI
    assert p.fornecedor_publico(CNPJ, nome, natureza_juridica="2062", cadastro=EXIBE) == {"classe": p.MEI, **MASCARADO}


@pytest.mark.parametrize("nome", [
    NOME_COMUM,
    "POSTO 2000 COMBUSTIVEIS LTDA",
    "MERCADO EXEMPLO LTDA CNPJ 33.444.555/0001-81",
    "MERCADO EXEMPLO LTDA 33444555000181",
    "MERCADO EXEMPLO LTDA 33 444 555 0001 81",
    f"MERCADO EXEMPLO LTDA {PONTUADO_COM_LETRAS}",
    "33.444.555/0001-81",                          # só o número, sem nome de ninguém
    "CONSORCIO EXEMPLO 2025/2026",
    "CONSORCIO EXEMPLO CONTRATO 123/2026",
    "CONSORCIO EXEMPLO CONTRATO 123456/2026-10",
    "CONSORCIO EXEMPLO 30/11/2026",
    "CONSORCIO EXEMPLO PROCESSO 23000.123456/2026-12",
    "MERCADO EXEMPLO LTDA TEL 3333-4444",
    "MERCADO EXEMPLO LTDA TEL (91) 98765-4321",
    "MERCADO EXEMPLO LTDA TEL 0800 123 4567",
    "MERCADO EXEMPLO LTDA IE 110.042.490.114",     # inscrição estadual de 12 algarismos
    "MERCADO EXEMPLO LTDA CAPITAL 123.456.789,09",
    "1001 UTILIDADES LTDA",
    "3 IRMAOS EXEMPLO LTDA",
    "MASTER10 COMERCIO LTDA",                      # oito letras e algarismos também são nome de empresa
    "SUPERMERCADO20 LTDA",                         # 14 posições com a forma de um CNPJ com letras
    "COMERCIO DE EXEMPLO LTDA",
    "A.B.C. EXEMPLO LTDA",
])
def test_outros_numeros_na_razao_social_nao_sao_sinal_de_uma_pessoa(nome):
    assert p.sinal_de_uma_pessoa(nome=nome) is None
    assert p.fornecedor_publico(CNPJ, nome, natureza_juridica="2062", cadastro=EXIBE) == {
        "classe": p.PESSOA_JURIDICA, "documento": CNPJ, "nome": nome}


def test_cnpj_basico_repetido_no_cadastro_fica_sem_confirmacao():
    for cadastro in (Cadastro(natureza="2054", repetido=True), Cadastro(natureza="2062", socios=(3, "1"), repetido=True),
                     Cadastro(natureza="2135", mei=True, repetido=True), Cadastro(natureza="2054", repetido=None)):
        assert classe(cadastro) == p.SEM_CONFIRMACAO
    assert classe(Cadastro(natureza="2054", repetido=False)) == p.PESSOA_JURIDICA
