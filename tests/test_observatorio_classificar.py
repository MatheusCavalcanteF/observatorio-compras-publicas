"""Classificação de itens sem código: regra, separação do que é informado, arquivo do modelo e contas da medição 19."""
import copy
import json
import math
import random

import pytest

from investigacao import m19_classificacao as m19
from observatorio import classificar as c

PNEU, PAPEL, CANETA, LEITE = 2610, 7530, 7510, 8910
CATALOGO = [("PNEU VEÍCULO AUTOMOTIVO", PNEU), ("PAPEL PARA IMPRESSÃO FORMATADO", PAPEL), ("CANETA ESFEROGRÁFICA", CANETA),
            ("LEITE EM PÓ", LEITE), ("SUPORTE", PAPEL), ("SUPORTE", CANETA)]
EXEMPLOS = [c.Exemplo("Pneu veículo automotivo, material carcaça: lona poliéster, dimensões: 175/70 R13", PNEU, "compra-1"),
            c.Exemplo("Pneu veículo automotivo, material carcaça: lona poliéster, dimensões: 185/65 R15", PNEU, "compra-2"),
            c.Exemplo("Caneta esferográfica, material: plástico, cor tinta: azul", CANETA, "compra-1"),
            c.Exemplo("Caneta esferográfica, material: plástico, cor tinta: preta", CANETA, "compra-3")]
PARAMETROS = c.Parametros(confianca_minima=0.6, margem_minima=0.05, peso_da_posicao=0.1)


@pytest.fixture(scope="module")
def modelo() -> c.Modelo:
    return c.treinar(EXEMPLOS, CATALOGO, PARAMETROS)


# ---------- normalização ----------

@pytest.mark.parametrize("texto,palavras", [
    ("PNEU  Veículo-Automotivo", ("pneu", "veiculo", "automotivo")),
    ("Leite em pó, com o soro", ("leite", "po", "soro")),
    ("Gasolina Gasolina, uso: automotivo", ("gasolina", "uso", "automotivo")),
    ("ＣＡＮＥＴＡ azul", ("caneta", "azul")),
    ("Cartucho HP 122XL 12 un", ("cartucho", "hp", "un")),
    ("a 1 % x", ()), ("", ()), ("   \n\t", ()), (None, ()), (math.nan, ()), (True, ()), (123, ()),
])
def test_normalizar(texto, palavras):
    assert c.normalizar(texto) == palavras


def test_nenhum_algarismo_entra_no_vocabulario():
    """Documento e telefone colados na descrição não chegam ao modelo, nem com letra no meio."""
    palavras = c.normalizar("Caneta 12345678000100 12.345.678/0001-00 12ABC34501DE35 (11) 90000-0000 A4 ²")
    assert not any(letra.isnumeric() for palavra in palavras for letra in palavra)
    assert palavras == ("caneta",)


# ---------- limiar, margem e recusas ----------

def test_texto_do_catalogo_e_reconhecido(modelo):
    resultado = modelo.classificar("PNEU VEÍCULO AUTOMOTIVO")
    assert (resultado.classe, resultado.motivo) == (PNEU, None)
    assert resultado.confianca == 1.0 and resultado.margem == 1.0


def test_descricao_com_caracteristicas_e_reconhecida(modelo):
    resultado = modelo.classificar("Caneta esferográfica material: plástico, cor tinta: azul, com 50 unidades na caixa 12")
    assert resultado.classe == CANETA and PARAMETROS.confianca_minima <= resultado.confianca < 1


@pytest.mark.parametrize("texto", ["", None, "   ", " - ", "10 x 20", math.nan])
def test_descricao_vazia_e_recusada(modelo, texto):
    assert modelo.classificar(texto) == c.Resultado(None, 0.0, 0.0, c.DESCRICAO_VAZIA)


@pytest.mark.parametrize("texto", ["trator agrícola", "caneta para quadro branco recarregável ponta redonda verde", "kit"])
def test_confianca_baixa_e_recusada(modelo, texto):
    resultado = modelo.classificar(texto)
    assert (resultado.classe, resultado.motivo) == (None, c.CONFIANCA_BAIXA) and resultado.confianca < PARAMETROS.confianca_minima


def test_mesmo_nome_em_duas_classes_e_empate(modelo):
    """O nome está no catálogo com as duas classes: a semelhança é total e, mesmo assim, não dá para escolher."""
    assert modelo.classificar("SUPORTE") == c.Resultado(None, 1.0, 0.0, c.EMPATE)
    assert modelo.candidatas("SUPORTE") == [(CANETA, 1.0), (PAPEL, 1.0)]  # no empate, o código menor vem primeiro


def test_os_limites_sao_inclusivos():
    candidatas = [(PNEU, 0.6), (PAPEL, 0.55)]
    assert c.decidir(candidatas, 0.6, 0.05).classe == PNEU
    assert c.decidir(candidatas, 0.600001, 0.05).motivo == c.CONFIANCA_BAIXA
    assert c.decidir(candidatas, 0.6, 0.050001).motivo == c.EMPATE
    # A confiança vem primeiro: sem ela, a margem não importa.
    assert c.decidir(candidatas, 0.7, 0.2).motivo == c.CONFIANCA_BAIXA


def test_margem_zero_nao_libera_empate():
    assert c.decidir([(PNEU, 0.9), (PAPEL, 0.9)], 0.5, 0.0) == c.Resultado(None, 0.9, 0.0, c.EMPATE)


def test_sem_segunda_classe_a_margem_e_a_propria_confianca():
    assert c.decidir([(PNEU, 0.8)], 0.5, 0.7) == c.Resultado(PNEU, 0.8, 0.8, None)


def test_palavra_desconhecida_diminui_a_confianca(modelo):
    antes, depois = (modelo.classificar(texto).confianca for texto in ("leite em pó", "leite em pó marciano"))
    assert depois < antes == 1.0


def test_o_comeco_do_texto_pesa_mais(modelo):
    """O nome do material costuma abrir a descrição. A palavra do fim é detalhe."""
    primeira = modelo.candidatas("caneta esferográfica pneu")
    assert primeira[0][0] == CANETA and primeira[0][1] > dict(modelo.candidatas("pneu caneta esferográfica"))[CANETA]


@pytest.mark.parametrize("campo,valor", [
    ("confianca_minima", 1.01), ("confianca_minima", 0), ("confianca_minima", -0.1), ("confianca_minima", math.nan), ("confianca_minima", "0.5"),
    ("confianca_minima", True), ("margem_minima", -0.01), ("margem_minima", math.inf), ("peso_da_posicao", -1), ("peso_da_posicao", None)])
def test_parametro_fora_do_intervalo_e_recusado(campo, valor):
    with pytest.raises(c.ModeloInvalido):
        c.Parametros(**{"confianca_minima": 0.6, "margem_minima": 0.05, "peso_da_posicao": 0.1, campo: valor})


# ---------- treino ----------

def test_palavra_de_uma_compra_so_nao_entra_no_modelo():
    """Texto raro pode ser nome de pessoa ou de lugar. Só entra o que o catálogo tem ou o que se repete entre compras."""
    exemplos = [*EXEMPLOS, c.Exemplo("Pneu veículo automotivo para a viatura de Fulano Exemplar", PNEU, "compra-9"),
                c.Exemplo("Pneu viatura Fulano Exemplar", PNEU, "compra-9")]
    vocabulario = {palavra for palavras, _ in c.treinar(exemplos, CATALOGO, PARAMETROS).documentos for palavra in palavras}
    assert {"pneu", "lona", "plastico"} <= vocabulario and not {"fulano", "exemplar", "viatura"} & vocabulario
    assert "formatado" in vocabulario  # só no catálogo


def test_palavra_do_catalogo_fica_mesmo_vista_numa_compra_so():
    modelo = c.treinar([c.Exemplo("Leite pó pneu raro", LEITE, "compra-1")], CATALOGO, PARAMETROS)
    assert (("leite", "po", "pneu"), LEITE) in modelo.documentos


def test_a_ordem_dos_exemplos_nao_muda_o_modelo(modelo):
    exemplos, catalogo = list(EXEMPLOS), list(CATALOGO)
    for semente in range(5):
        random.Random(semente).shuffle(exemplos)
        random.Random(semente).shuffle(catalogo)
        outro = c.treinar(exemplos + exemplos, catalogo, PARAMETROS)
        assert outro.versao == modelo.versao and outro.texto() == modelo.texto()
        assert outro.candidatas("caneta plástica para pneu") == modelo.candidatas("caneta plástica para pneu")


def test_a_versao_muda_com_o_conteudo_e_com_os_limites(modelo):
    versoes = {modelo.versao, c.treinar(EXEMPLOS, CATALOGO[:-1], PARAMETROS).versao, c.treinar(EXEMPLOS[:-1], CATALOGO, PARAMETROS).versao,
               c.treinar(EXEMPLOS, CATALOGO, c.Parametros(0.61, 0.05, 0.1)).versao}
    assert len(versoes) == 4


@pytest.mark.parametrize("classe", [None, "2610", 0, -1, True, 2610.0])
def test_classe_que_nao_e_codigo_nao_treina(classe):
    with pytest.raises(c.ModeloInvalido):
        c.treinar([], [("PNEU", classe)], PARAMETROS)


def test_treino_sem_texto_util_e_recusado():
    with pytest.raises(c.ModeloInvalido, match="nenhum documento"):
        c.treinar([], [("123", PNEU)], PARAMETROS)


# ---------- arquivo do modelo ----------

def test_ida_e_volta_pelo_arquivo(modelo, tmp_path):
    c.gravar(modelo, tmp_path / "modelo.json")
    lido = c.carregar(tmp_path / "modelo.json")
    assert (lido.versao, lido.parametros, lido.documentos) == (modelo.versao, modelo.parametros, modelo.documentos)
    for texto in ("pneu", "caneta azul", "suporte", "", "leite em pó integral", "papel formatado para impressão"):
        assert lido.classificar(texto) == modelo.classificar(texto)
    conteudo = (tmp_path / "modelo.json").read_bytes()
    assert conteudo == modelo.texto().encode("utf-8") and b"\r" not in conteudo
    assert [arquivo.name for arquivo in tmp_path.iterdir()] == ["modelo.json"]


def _trocar(campo, valor):
    return lambda conteudo: {**conteudo, campo: valor}


def _primeiro(documento):
    return lambda conteudo: {**conteudo, "documentos": [documento, *conteudo["documentos"][1:]]}


@pytest.mark.parametrize("mudar", [
    _trocar("formato", 2), _trocar("formato", True), _trocar("metodo", "outro"), _trocar("a_mais", 1), _trocar("versao", "0" * 16),
    _trocar("parametros", {"confianca_minima": 0.6, "margem_minima": 0.05}), _trocar("parametros", [0.6, 0.05, 0.1]),
    _trocar("parametros", {"confianca_minima": 0.01, "margem_minima": 0.05, "peso_da_posicao": 0.1}),
    _trocar("documentos", []), _trocar("documentos", {}), _trocar("documentos", None),
    _primeiro(["caneta", "7510"]), _primeiro(["caneta", True]), _primeiro(["Caneta", 7510]), _primeiro(["caneta 123", 7510]), _primeiro(["", 7510]),
    _primeiro(["caneta  azul", 7510]), _primeiro(["caneta caneta", 7510]), _primeiro(["caneta"]), _primeiro("caneta"), _primeiro([7510, "caneta"]),
    lambda conteudo: {**conteudo, "documentos": conteudo["documentos"][::-1]},
    lambda conteudo: {**conteudo, "documentos": conteudo["documentos"][:-1]},
    lambda conteudo: {**conteudo, "documentos": [conteudo["documentos"][0], *conteudo["documentos"]]},
    lambda conteudo: {campo: valor for campo, valor in conteudo.items() if campo != "versao"}, lambda conteudo: [conteudo], lambda conteudo: None])
def test_arquivo_mexido_e_recusado(modelo, tmp_path, mudar):
    caminho = tmp_path / "modelo.json"
    caminho.write_text(json.dumps(mudar(json.loads(modelo.texto()))), encoding="utf-8")
    with pytest.raises(c.ModeloInvalido):
        c.carregar(caminho)


@pytest.mark.parametrize("conteudo", [
    b"", b"{", b"\x80\x04K\x01.", b"\xff\xfe{}", b"[" * 100_000, b'{"formato": NaN}', b'{"formato": 1, "formato": 1}'])
def test_arquivo_que_nao_e_json_e_recusado_sem_executar_nada(tmp_path, conteudo):
    (tmp_path / "modelo.json").write_bytes(conteudo)
    with pytest.raises(c.ModeloInvalido):
        c.carregar(tmp_path / "modelo.json")


@pytest.mark.parametrize("palavras", [("caneta", "caneta"), ("Caneta",), ("caneta", "a4"), ("çanéta",)])
def test_texto_nao_normalizado_e_recusado_mesmo_com_a_versao_refeita(tmp_path, palavras):
    (tmp_path / "modelo.json").write_text(c.Modelo([(palavras, CANETA)], PARAMETROS).texto(), encoding="utf-8")
    with pytest.raises(c.ModeloInvalido, match="não foi normalizado"):
        c.carregar(tmp_path / "modelo.json")


def test_campo_repetido_no_arquivo_e_recusado(modelo, tmp_path):
    (tmp_path / "modelo.json").write_text(modelo.texto().replace('{"formato": 1,', '{"formato": 1, "formato": 1,'), encoding="utf-8")
    with pytest.raises(c.ModeloInvalido, match="não é um JSON válido"):
        c.carregar(tmp_path / "modelo.json")


def test_arquivo_que_falta_e_recusado(tmp_path):
    with pytest.raises(c.ModeloInvalido, match="não pôde ser lido"):
        c.carregar(tmp_path / "nada.json")


# ---------- separação entre informado e inferido ----------

def test_item_sem_codigo_ganha_so_campos_proprios(modelo):
    registro = {"descricao": "Caneta esferográfica", "codigo": None, "classe": None, "preco": 1.5}
    antes = copy.deepcopy(registro)
    anotado = c.anotar(registro, modelo)
    assert registro == antes
    assert {campo: anotado[campo] for campo in antes} == antes  # código e classe continuam vazios
    assert set(anotado) - set(antes) == set(c.CAMPOS_DA_INFERENCIA)
    assert (anotado["classe_inferida"], anotado["origem"], anotado["metodo"], anotado["versao_modelo"]) == (
        CANETA, "inferido", c.METODO, modelo.versao)
    assert anotado["confianca"] == 1.0 and anotado["motivo"] is None


def test_o_codigo_de_cada_fonte_esta_na_lista():
    """Acervo, módulo de contratações, pesquisa de preços e PNCP dão nomes diferentes ao mesmo código."""
    assert {"codigo", "codItemCatalogo", "codigoItemCatalogo", "catalogoCodigoItem"} <= set(c.CAMPOS_INFORMADOS)


@pytest.mark.parametrize("campo", c.CAMPOS_INFORMADOS)
@pytest.mark.parametrize("valor", [9999, "9999", 0, math.nan])
def test_codigo_ou_classe_informado_nunca_recebe_inferencia(modelo, campo, valor):
    """A descrição aponta outra classe. O que o órgão informou fica, sozinho. Valor estranho no campo não libera a inferência."""
    registro = {"descricao": "Caneta esferográfica", campo: valor}
    assert c.anotar(registro, modelo) == registro


@pytest.mark.parametrize("campo", ["codigo", "classe"])
def test_codigo_que_chega_depois_apaga_a_inferencia_antiga(modelo, campo):
    anotado = c.anotar({"descricao": "Caneta esferográfica", "codigo": None, "classe": None}, modelo)
    informado = c.anotar({**anotado, campo: PNEU}, modelo)
    assert informado[campo] == PNEU and not set(informado) & set(c.CAMPOS_DA_INFERENCIA)


@pytest.mark.parametrize("vazio", [None, "", "  "])
def test_campo_informado_vazio_nao_conta_como_informado(modelo, vazio):
    anotado = c.anotar({"descricao": "Caneta esferográfica", "codigo": vazio, "codigoClasse": vazio}, modelo)
    assert anotado["classe_inferida"] == CANETA and anotado["codigo"] == vazio


@pytest.mark.parametrize("texto,motivo", [("", c.DESCRICAO_VAZIA), ("trator agrícola", c.CONFIANCA_BAIXA), ("Suporte", c.EMPATE)])
def test_recusa_diz_o_motivo_e_nao_se_apresenta_como_inferencia(modelo, texto, motivo):
    anotado = c.anotar({"descricao": texto}, modelo)
    assert (anotado["classe_inferida"], anotado["origem"], anotado["motivo"]) == (None, None, motivo)


@pytest.mark.parametrize("tipo", [{"materialOuServico": "S"}, {"materialOuServico": " s "}, {"materialOuServicoNome": "Serviço"},
                                  {"tipo": "serviço"}, {"tipo": "SERVICO"}])
def test_servico_nao_recebe_classe_de_material(modelo, tipo):
    anotado = c.anotar({"descricao": "Caneta esferográfica", **tipo}, modelo)
    assert (anotado["classe_inferida"], anotado["motivo"]) == (None, c.NAO_E_MATERIAL)


@pytest.mark.parametrize("tipo", [{"materialOuServico": "M", "materialOuServicoNome": "Material"}, {"tipo": "material"}, {"tipo": None}])
def test_material_ou_tipo_ausente_segue_para_a_classificacao(modelo, tipo):
    assert c.anotar({"descricao": "Caneta esferográfica", **tipo}, modelo)["classe_inferida"] == CANETA


def test_anotar_de_novo_troca_so_a_inferencia(modelo):
    outro = c.treinar(EXEMPLOS, CATALOGO, c.Parametros(0.9, 0.05, 0.1))
    registro = {"descricao": "Caneta esferográfica plástico"}
    primeira = c.anotar(registro, modelo)
    segunda = c.anotar(primeira, outro)
    assert segunda == c.anotar(registro, outro) and segunda["versao_modelo"] != primeira["versao_modelo"]


@pytest.mark.parametrize("campo", c.CAMPOS_DA_INFERENCIA)
def test_campo_alheio_com_o_mesmo_nome_nao_e_sobrescrito(modelo, campo):
    with pytest.raises(c.CampoOcupado, match=campo):
        c.anotar({"descricao": "Caneta esferográfica", campo: "da fonte"}, modelo)


def test_campos_alheios_com_todos_os_nomes_tambem_ficam(modelo):
    with pytest.raises(c.CampoOcupado):
        c.anotar({"descricao": "Caneta esferográfica", **dict.fromkeys(c.CAMPOS_DA_INFERENCIA, "da fonte")}, modelo)


def test_descricao_em_outro_campo(modelo):
    assert c.anotar({"descricaoResumida": "Caneta esferográfica"}, modelo, "descricaoResumida")["classe_inferida"] == CANETA
    with pytest.raises(KeyError):
        c.anotar({"outro": "Caneta"}, modelo)


# ---------- divisão sem vazamento ----------

def itens(quantas_compras: int = 200, por_compra: int = 4) -> list[dict]:
    return [{"compra": f"c{numero:04d}", "item": i} for numero in range(quantas_compras) for i in range(por_compra)]


def test_mesma_compra_fica_numa_parte_so():
    partes = m19.dividir(itens())
    compras = {nome: {item["compra"] for item in lista} for nome, lista in partes.items()}
    assert list(partes) == ["treino", "validacao", "teste"] and all(compras.values())
    assert sum(len(lista) for lista in partes.values()) == 800
    assert not (compras["treino"] & compras["validacao"] or compras["treino"] & compras["teste"] or compras["validacao"] & compras["teste"])
    m19.conferir_divisao(partes)


def test_divisao_segue_as_parcelas_e_a_semente():
    tamanhos = {nome: len({item["compra"] for item in lista}) for nome, lista in m19.dividir(itens(4000, 1)).items()}
    for nome, parcela in m19.PARCELAS.items():
        assert tamanhos[nome] / 4000 == pytest.approx(parcela, abs=0.03)
    assert m19.dividir(itens()) == m19.dividir(itens()) != m19.dividir(itens(), semente=1)


def test_divisao_nao_depende_da_ordem_nem_dos_outros_itens():
    """A parte de uma compra depende só dela: base maior não passa compra do teste para o treino."""
    embaralhados = itens()
    random.Random(3).shuffle(embaralhados)
    de = {item["compra"]: nome for nome, lista in m19.dividir(itens(100)).items() for item in lista}
    para = {item["compra"]: nome for nome, lista in m19.dividir(embaralhados).items() for item in lista}
    assert all(para[compra] == nome for compra, nome in de.items())


def test_compras_da_mesma_licitacao_ficam_juntas():
    juntas = m19.juntar_compras([{"compra": "c9", "controle": "x"}, {"compra": "c2", "controle": "x"}, {"compra": "c5", "controle": "y"}])
    assert [item["compra"] for item in juntas] == ["c2", "c2", "c5"]
    with pytest.raises(m19.Vazamento, match="mais de um número de controle"):
        m19.juntar_compras([{"compra": "c1", "controle": "x"}, {"compra": "c1", "controle": "y"}])


@pytest.mark.parametrize("controle", [None, "", "  "])
def test_compras_sem_numero_de_controle_nao_viram_uma_so(controle):
    with pytest.raises(m19.Vazamento, match="sem número de controle"):
        m19.juntar_compras([{"compra": "c1", "controle": controle}, {"compra": "c2", "controle": controle}])


def test_vazamento_e_acusado():
    partes = m19.dividir(itens())
    partes["treino"].append(partes["teste"][0])
    with pytest.raises(m19.Vazamento, match="treino e teste"):
        m19.conferir_divisao(partes)


@pytest.mark.parametrize("compra", [None, ""])
def test_item_sem_compra_nao_entra_na_divisao(compra):
    with pytest.raises(m19.Vazamento, match="sem a chave da compra"):
        m19.dividir([{"compra": compra}])


# ---------- contas ----------

def previsao(informada, candidatas, compra="c1"):
    return m19.Previsao(informada, tuple(candidatas), compra)


PREVISOES = [previsao(1, [(1, 0.9), (2, 0.1)]), previsao(1, [(1, 0.8), (2, 0.7)], "c2"), previsao(1, [(2, 0.7), (1, 0.2)], "c3"),
             previsao(2, [(2, 0.6)], "c3"), previsao(2, []), previsao(3, [(3, 0.3)])]


def test_precisao_e_cobertura():
    assert m19.desempenho(PREVISOES, 0.5, 0.05) == {"itens": 6, "inferidos": 4, "acertos": 3, "precisao": 0.75, "cobertura": 0.6667}
    assert m19.desempenho(PREVISOES, 0.5, 0.2) == {"itens": 6, "inferidos": 3, "acertos": 2, "precisao": 0.6667, "cobertura": 0.5}


def test_sem_nenhuma_inferencia_a_precisao_nao_existe():
    """Zero de zero não é 0% nem 100%."""
    assert m19.desempenho(PREVISOES, 0.99, 0.0) == {"itens": 6, "inferidos": 0, "acertos": 0, "precisao": None, "cobertura": 0.0}
    assert m19.desempenho([], 0.5, 0.0) == {"itens": 0, "inferidos": 0, "acertos": 0, "precisao": None, "cobertura": None}


def test_intervalo_so_existe_quando_ha_acerto_e_erro():
    decisoes = [(previsao(1, [], f"c{numero}"), 1 if numero % 4 else 2) for numero in range(40)]
    conta = m19._com_intervalo(decisoes)
    assert conta["precisao"] == 0.75 and conta["compras"] == 40
    assert conta["ic95_da_precisao"][0] < 0.75 < conta["ic95_da_precisao"][1]
    for todas in (1, 2):
        assert "ic95_da_precisao" not in m19._com_intervalo([(previsao(1, []), todas)] * 5)
    # Uma compra só, com acerto e erro: reamostrar uma compra devolve sempre ela mesma.
    assert "ic95_da_precisao" not in m19._com_intervalo([(previsao(1, []), 1), (previsao(1, []), 2)])
    # Compras de tamanhos diferentes com a mesma taxa: qualquer sorteio dá 0,5.
    mesma_taxa = [(previsao(1, [], compra), classe) for compra, vezes in (("c1", 1), ("c2", 2)) for classe in (1, 2) for _ in range(vezes)]
    assert m19._com_intervalo(mesma_taxa) == {"compras": 2, "itens": 6, "inferidos": 6, "acertos": 3, "precisao": 0.5, "cobertura": 1.0}


def test_classe_so_conta_como_precisa_quando_acerta_dos_dois_lados():
    """A classe 2 acerta o único item dela que inferiu, mas metade do que foi posto nela é de outra classe."""
    contas = m19.classes_por_suporte(m19.por_classe(PREVISOES, 0.5, 0.05, {}), (1, 3))
    assert contas["1_itens_ou_mais"] == {
        "classes": 3, "sem_nenhuma_inferencia": 1, "com_95_ou_mais_nos_itens_da_classe": 1, "com_95_ou_mais_nas_atribuicoes": 1,
        "com_95_ou_mais_nas_duas": 0, "com_cobertura_abaixo_de_metade": 1}
    assert contas["3_itens_ou_mais"]["classes"] == 1


def test_novidade_separa_o_que_o_treino_ja_viu():
    def item(numero, texto, pdm, unidade):
        return {"longa": texto, "pdm": pdm, "unidade": unidade, "compra": f"c{numero}"}
    treino = [item(1, "Caneta azul 10", 7, "u1")]
    textos = {("caneta", "azul")}
    teste = [item(2, "CANETA, AZUL 20", 7, "u2"), item(3, "Lápis", 8, "u1")]
    saida = m19.por_novidade(teste, [previsao(1, [(1, 0.9)]), previsao(1, [(2, 0.9)])], treino, textos, (0.5, 0.05))
    # O número não conta: para o modelo, os dois primeiros textos são o mesmo.
    assert [(saida[nome]["visto_no_treino"]["acertos"], saida[nome]["novo"]["acertos"]) for nome in ("texto", "pdm", "unidade_compradora")] == [
        (1, 0), (1, 0), (0, 1)]


@pytest.mark.parametrize("texto,visto", [("Caneta azul marcabeta", 1), ("Azul caneta", 0), ("Caneta", 0), ("Marcabeta", 0)])
def test_palavra_que_o_modelo_nao_conhece_nao_faz_um_texto_novo(texto, visto):
    teste = [{"longa": texto, "pdm": 8, "unidade": "u2", "compra": "c2"}]
    saida = m19.por_novidade(teste, [previsao(1, [(1, 0.9)])], [], {("caneta", "azul")}, (0.5, 0.05))
    assert saida["texto"]["visto_no_treino"]["itens"] == visto


def test_curva_perde_cobertura_quando_o_limite_sobe():
    curva = m19.curva(PREVISOES, (0.5, 0.65, 0.85), (0.01, 0.2))
    assert [(linha["confianca_minima"], linha["margem_minima"]) for linha in curva] == [
        (0.5, 0.01), (0.65, 0.01), (0.85, 0.01), (0.5, 0.2), (0.65, 0.2), (0.85, 0.2)]
    coberturas = [linha["cobertura"] for linha in curva]
    assert coberturas[:3] == sorted(coberturas[:3], reverse=True) and coberturas[3:] == sorted(coberturas[3:], reverse=True)
    assert all(com_margem <= sem for sem, com_margem in zip(coberturas[:3], coberturas[3:]))


def test_metricas_por_classe_com_classe_sem_previsao():
    linhas = {linha["classe"]: linha for linha in m19.por_classe(PREVISOES, 0.5, 0.05, {1: "CLASSE UM", 2: "CLASSE DOIS"})}
    # A classe 1 tem três itens: dois certos e um inferido como 2, que pesa na precisão da 2 e no acerto da 1.
    assert linhas[1] == {"classe": 1, "nome": "CLASSE UM", "itens": 3, "compras": 3, "inferidos": 3, "acertos": 2, "cobertura": 1.0,
                         "precisao_nos_itens_da_classe": 0.6667, "atribuidos_a_classe": 2, "precisao_da_atribuicao": 1.0}
    assert (linhas[2]["atribuidos_a_classe"], linhas[2]["precisao_da_atribuicao"], linhas[2]["cobertura"]) == (2, 0.5, 0.5)
    assert linhas[3] == {"classe": 3, "nome": None, "itens": 1, "compras": 1, "inferidos": 0, "acertos": 0, "cobertura": 0.0,
                         "precisao_nos_itens_da_classe": None, "atribuidos_a_classe": 0, "precisao_da_atribuicao": None}


def test_classe_so_atribuida_por_engano_aparece():
    linhas = {linha["classe"]: linha for linha in m19.por_classe([previsao(1, [(7, 0.9)])], 0.5, 0.05, {})}
    assert (linhas[7]["itens"], linhas[7]["cobertura"], linhas[7]["atribuidos_a_classe"], linhas[7]["precisao_da_atribuicao"]) == (0, None, 1, 0.0)


def test_confusoes_so_trazem_classe():
    assert m19.confusoes(PREVISOES + [previsao(1, [(2, 0.9)], "c9")], 0.5, 0.05, {1: "CLASSE UM", 2: "CLASSE DOIS"}) == [
        {"informada": 1, "nome_da_informada": "CLASSE UM", "inferida": 2, "nome_da_inferida": "CLASSE DOIS", "itens": 2, "compras": 2}]


def test_escolha_exige_precisao_em_todas_as_formas_do_texto():
    boa, ruim = [previsao(1, [(1, 0.9)])] * 20, [previsao(1, [(1, 0.9)])] * 10 + [previsao(1, [(2, 0.6)])] * 10
    escolha = m19.melhor_limite({"curta": boa, "sem nome": ruim}, 0.95, (0.5, 0.7, 0.8), (0.01,))
    assert (escolha["confianca_minima"], escolha["cobertura_media"]) == (0.8, 0.75)  # 0,7 empata, e vale o mais exigente
    assert m19.melhor_limite({"curta": [previsao(1, [(2, 1.0)])]}, 0.95, (0.5,), (0.01,)) is None
    # Limite que não deixa passar nada numa das formas não tem precisão para mostrar, e não serve.
    assert m19.melhor_limite({"curta": boa, "sem nome": ruim[10:]}, 0.95, (0.7,), (0.01,)) is None


def test_texto_sem_o_nome_do_catalogo():
    texto = m19.sem_o_nome("LEITE EM PÓ, ORIGEM: DE VACA, LEITE/SORO, TEOR GORDURA: INTEGRAL", "LEITE EM PÓ")
    assert c.normalizar(texto) == ("origem", "vaca", "teor", "gordura", "integral")


def test_consulta_ao_nome_do_catalogo():
    nomes = m19.nomes_do_catalogo([*CATALOGO, ("PNEU", 9999), ("123", 1)])
    assert m19.pela_consulta("Pneu veículo automotivo, aro 13", nomes) == PNEU  # vale o nome mais longo
    assert m19.pela_consulta("Pneu de bicicleta", nomes) == 9999
    assert m19.pela_consulta("Suporte de mesa", nomes) is None  # duas classes
    assert m19.pela_consulta("Aro para pneu", nomes) is None and m19.pela_consulta("", nomes) is None
