"""Classificação de itens sem código: regra, separação do que é informado, arquivo do modelo e contas da medição 19."""
import copy
import csv
import io
import json
import math
import random
from pathlib import Path

import pytest

from investigacao import comum
from investigacao import m19_classificacao as m19
from investigacao.coleta import Resposta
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


# ---------- consulta ao nome do catálogo ----------

@pytest.mark.parametrize("texto", [
    "CANETA ESFEROGRÁFICA", "Caneta esferográfica, corpo de metal", "Caneta esferografica; azul", "Caneta esferográfica.",
    "Caneta esferográfica - tinta azul", "Caneta esferográfica\nazul",
    "Caneta esferográfica material: plástico", "Caneta esferográfica cor tinta: azul, material: plástico",
    "Caneta Esferográfica Caneta Esferográfica, Material:Plástico", "Caneta (esferográfica) azul"])
def test_nome_do_catalogo_que_termina_ali_da_a_classe(modelo, texto):
    assert modelo.classificar(texto) == c.Resultado(CANETA, 1.0, 1.0, None, c.CONSULTA, "caneta esferografica")


@pytest.mark.parametrize("texto", [
    "Caneta esferográfica retrátil, azul",  # outra palavra continua o nome
    "Caneta esferográfica para quadro", "Caneta esferográfica 07mm, azul", "Caneta esferográfica 0,7 mm azul",
    "Caneta esferográfica-tinteiro, azul", "Caneta esferográfica/lapiseira", "Caneta esferográfica + lápis", "Caneta esferográfica (kit)",
    "Caneta esferográfica: azul",  # nome colado nos dois-pontos é rótulo de característica
    "Caneta esferográfica retrátil: azul",  # "retrátil" não é característica do catálogo
    "Caneta esferográfica/material: azul", "Caneta esferográfica (material: metal)",
    "Para caneta esferográfica, carga azul", "Sem caneta esferográfica, vazio", "Caneta de esferográfica, azul",
    "Estojo, caneta esferográfica", "Esferográfica caneta", "Caneta, material: esferográfica dura", "", "12"])
def test_nome_que_continua_ou_nao_abre_o_texto_nao_e_consulta(modelo, texto):
    assert modelo.consultar(texto) is None and modelo.classificar(texto).metodo != c.CONSULTA


def test_nome_de_duas_classes_nao_decide_nem_cai_para_um_nome_mais_curto():
    """O nome mais longo é o que o texto diz. Se ele está em duas classes, o mais curto, de uma só, seria um chute."""
    modelo = c.treinar([], [("SUPORTE", PNEU), ("SUPORTE PAPEL", PAPEL), ("SUPORTE PAPEL", CANETA)], PARAMETROS)
    assert modelo.consultar("Suporte, metal") == c.Consulta("suporte", (PNEU,))
    assert modelo.consultar("Suporte papel, metal") == c.Consulta("suporte papel", (CANETA, PAPEL))
    resultado = modelo.classificar("Suporte papel")
    assert (resultado.classe, resultado.motivo, resultado.metodo) == (None, c.EMPATE, c.SEMELHANCA)


def test_vale_o_nome_mais_longo_que_termina_num_limite():
    modelo = c.treinar([], [("PORTA", PNEU), ("PORTA OBJETO", PAPEL)], PARAMETROS)
    assert modelo.consultar("Porta objeto, vidro").classes == (PAPEL,)
    assert modelo.consultar("Porta, madeira").classes == (PNEU,)
    assert modelo.consultar("Porta objeto conjugado, vidro") is None
    assert modelo.consultar("Porta, objeto, vidro").classes == (PAPEL,)  # há nome de catálogo com vírgula e parêntese no meio


def test_com_e_sem_fazem_parte_do_nome():
    modelo = c.treinar([], [("PÃO COM GLÚTEN", PNEU), ("PÃO SEM GLÚTEN", LEITE)], PARAMETROS)
    assert modelo.consultar("Pão com glúten, francês") == c.Consulta("pao com gluten", (PNEU,))
    assert modelo.consultar("Pão sem glúten, francês").classes == (LEITE,) and modelo.consultar("Pão glúten, francês") is None


def test_nome_sem_palavra_so_de_letras_tambem_e_consultado():
    modelo = c.treinar([], [*CATALOGO, ("A4", PAPEL)], PARAMETROS)
    assert modelo.classificar("A4") == c.Resultado(PAPEL, 1.0, 1.0, None, c.CONSULTA, "a4")
    assert modelo.classificar("A3").motivo == c.DESCRICAO_VAZIA


def test_numero_do_nome_conta():
    """Sem o número, "papel A4" viraria "papel", que é outro material."""
    modelo = c.treinar([], [("PAPEL", PNEU), ("PAPEL A4", PAPEL)], PARAMETROS)
    assert modelo.consultar("Papel A4, 75 g/m2").classes == (PAPEL,)
    assert modelo.consultar("Papel A3, 75 g/m2") is None
    assert modelo.consultar("Papel 2,5 kg") is None and modelo.consultar("Papel 1.000 folhas") is None
    broca = c.treinar([], [("BROCA 2", PNEU)], PARAMETROS)
    assert broca.consultar("Broca 2, aço") and broca.consultar("Broca 2.") and not broca.consultar("Broca 2,5 mm")


def test_rotulo_de_uma_compra_so_nao_abre_caminho():
    """Só vale como característica o que aparece com dois-pontos em pelo menos duas compras do treino."""
    textos = ["Pneu veículo automotivo, medida especial: x", "Pneu veículo automotivo, dimensões: 10"]
    modelo = c.treinar([c.Exemplo(texto, PNEU, f"compra-{n}") for n, texto in enumerate([textos[0], textos[1], textos[1]])], CATALOGO, PARAMETROS)
    assert modelo.rotulos == ("dimensoes",)
    colados = [c.Exemplo("Pneu veículo automotivo dimensões: 10, cor: preta", PNEU, f"compra-{n}") for n in (1, 2)]
    assert c.treinar(colados, CATALOGO, PARAMETROS).rotulos == ("cor",)  # antes da primeira vírgula vem o nome do material
    assert modelo.consultar("Pneu veículo automotivo dimensões: 10") and not modelo.consultar("Pneu veículo automotivo medida especial: x")


def test_nome_de_catalogo_sem_nenhum_termo_nao_entra(tmp_path):
    modelo = c.treinar([], [*CATALOGO, ("---", PNEU)], PARAMETROS)
    c.gravar(modelo, tmp_path / "modelo.json")
    assert c.carregar(tmp_path / "modelo.json").versao == modelo.versao == c.treinar([], CATALOGO, PARAMETROS).versao


def test_item_igual_a_um_nome_do_catalogo_nao_se_repete(modelo):
    com_o_nome = c.treinar([*EXEMPLOS, c.Exemplo("Caneta esferográfica", CANETA, "compra-1")], CATALOGO, PARAMETROS)
    assert com_o_nome.itens == modelo.itens and (("caneta", "esferografica"), CANETA) in modelo.documentos


def test_sem_catalogo_nao_ha_consulta():
    modelo = c.treinar(EXEMPLOS, [], PARAMETROS)
    assert modelo.consultar("Caneta esferográfica") is None
    assert modelo.classificar("Caneta esferográfica, material: plástico, cor tinta: azul").metodo == c.SEMELHANCA


# ---------- limiar, margem e recusas ----------

def test_sem_consulta_vale_a_semelhanca(modelo):
    resultado = modelo.classificar("Esferográfica caneta, material plástico, cor tinta azul")
    assert (resultado.classe, resultado.metodo, resultado.nome_no_catalogo) == (CANETA, c.SEMELHANCA, None)
    assert PARAMETROS.confianca_minima <= resultado.confianca < 1


@pytest.mark.parametrize("texto", ["", None, "   ", " - ", "10 x 20", math.nan])
def test_descricao_vazia_e_recusada(modelo, texto):
    assert modelo.classificar(texto) == c.Resultado(None, 0.0, 0.0, c.DESCRICAO_VAZIA)


@pytest.mark.parametrize("texto", ["trator agrícola", "caneta para quadro branco recarregável ponta redonda verde", "kit"])
def test_confianca_baixa_e_recusada(modelo, texto):
    resultado = modelo.classificar(texto)
    assert (resultado.classe, resultado.motivo) == (None, c.CONFIANCA_BAIXA) and resultado.confianca < PARAMETROS.confianca_minima


def test_mesmo_nome_em_duas_classes_e_empate(modelo):
    """O nome está no catálogo com as duas classes: a semelhança é total e, mesmo assim, não dá para escolher."""
    assert modelo.classificar("SUPORTE") == c.Resultado(None, 1.0, 0.0, c.EMPATE, c.SEMELHANCA)
    assert modelo.candidatas("SUPORTE") == [(CANETA, 1.0), (PAPEL, 1.0)]  # no empate, o código menor vem primeiro


def test_os_limites_sao_inclusivos():
    candidatas = [(PNEU, 0.6), (PAPEL, 0.55)]
    assert c.decidir(candidatas, 0.6, 0.05).classe == PNEU
    assert c.decidir(candidatas, 0.600001, 0.05).motivo == c.CONFIANCA_BAIXA
    assert c.decidir(candidatas, 0.6, 0.050001).motivo == c.EMPATE
    # A confiança vem primeiro: sem ela, a margem não importa.
    assert c.decidir(candidatas, 0.7, 0.2).motivo == c.CONFIANCA_BAIXA


def test_margem_zero_nao_libera_empate():
    assert c.decidir([(PNEU, 0.9), (PAPEL, 0.9)], 0.5, 0.0) == c.Resultado(None, 0.9, 0.0, c.EMPATE, c.SEMELHANCA)


def test_sem_segunda_classe_a_margem_e_a_propria_confianca():
    assert c.decidir([(PNEU, 0.8)], 0.5, 0.7) == c.Resultado(PNEU, 0.8, 0.8, None, c.SEMELHANCA)


def test_palavra_desconhecida_diminui_a_confianca(modelo):
    antes, depois = (modelo.candidatas(texto)[0][1] for texto in ("leite em pó", "leite em pó marciano"))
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
               c.treinar(EXEMPLOS, CATALOGO, c.Parametros(0.61, 0.05, 0.1)).versao,
               c.Modelo(modelo.itens, PARAMETROS, modelo.catalogo, modelo.rotulos[1:]).versao}
    assert len(versoes) == 5


@pytest.mark.parametrize("classe", [None, "2610", 0, -1, True, 2610.0])
def test_classe_que_nao_e_codigo_nao_treina(classe):
    with pytest.raises(c.ModeloInvalido):
        c.treinar([], [("PNEU", classe)], PARAMETROS)


def test_exemplos_podem_vir_de_um_gerador(modelo):
    assert c.treinar(iter(EXEMPLOS), iter(CATALOGO), PARAMETROS).versao == modelo.versao


def test_treino_sem_texto_util_e_recusado():
    with pytest.raises(c.ModeloInvalido, match="nenhum documento"):
        c.treinar([], [("123", PNEU)], PARAMETROS)


# ---------- arquivo do modelo ----------

def test_ida_e_volta_pelo_arquivo(modelo, tmp_path):
    c.gravar(modelo, tmp_path / "modelo.json")
    lido = c.carregar(tmp_path / "modelo.json")
    for campo in ("versao", "parametros", "itens", "catalogo", "rotulos", "documentos"):
        assert getattr(lido, campo) == getattr(modelo, campo) != ()
    for texto in ("pneu", "caneta azul", "suporte", "", "leite em pó integral", "papel formatado para impressão", "Leite em pó, integral",
                  "caneta esferográfica material: metal"):
        assert lido.classificar(texto) == modelo.classificar(texto)
    conteudo = (tmp_path / "modelo.json").read_bytes()
    assert conteudo == modelo.texto().encode("utf-8") and b"\r" not in conteudo
    assert [arquivo.name for arquivo in tmp_path.iterdir()] == ["modelo.json"]


@pytest.mark.parametrize("onde", ["modelo.json", "docs/modelo.json", "build/modelo.json", "dados/../docs/modelo.json"])
def test_modelo_nao_vai_para_pasta_versionada(modelo, onde):
    destino = (comum.PASTA_DADOS.parent / onde).resolve()
    havia_pasta = destino.parent.exists()
    with pytest.raises(ValueError, match="dados/"):
        c.gravar(modelo, comum.PASTA_DADOS.parent / onde)
    assert not destino.exists() and not destino.with_name("modelo.json.parcial").exists() and destino.parent.exists() == havia_pasta


def test_modelo_nao_vai_para_outro_repositorio(modelo, tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="dados/"):
        c.gravar(modelo, tmp_path / "a" / "modelo.json")
    assert [arquivo.name for arquivo in tmp_path.iterdir()] == [".git"]


def test_modelo_pode_ir_para_dados(modelo, tmp_path, monkeypatch):
    """Um projeto de mentira, para o teste não escrever na pasta `dados/` de verdade."""
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(comum, "PASTA_DADOS", tmp_path / "dados")
    destino = tmp_path / "dados" / "derivado" / "modelo.json"
    c.gravar(modelo, destino)
    assert c.carregar(destino).versao == modelo.versao and [arquivo.name for arquivo in destino.parent.iterdir()] == ["modelo.json"]


def test_falha_na_gravacao_do_modelo_preserva_o_arquivo_e_nao_deixa_sobra(modelo, tmp_path, monkeypatch):
    destino = tmp_path / "modelo.json"
    destino.write_text("antigo", encoding="utf-8")

    def falhar(*_):
        raise PermissionError("arquivo em uso")
    monkeypatch.setattr(Path, "replace", falhar)
    with pytest.raises(PermissionError, match="em uso"):
        c.gravar(modelo, destino)
    assert [arquivo.name for arquivo in tmp_path.iterdir()] == ["modelo.json"] and destino.read_text(encoding="utf-8") == "antigo"


def _trocar(campo, valor):
    return lambda conteudo: {**conteudo, campo: valor}


def _primeiro(documento, lista="itens"):
    return lambda conteudo: {**conteudo, lista: [documento, *conteudo[lista][1:]]}


def _lista(nome, mudar):
    return lambda conteudo: {**conteudo, nome: mudar(conteudo[nome])}


@pytest.mark.parametrize("mudar", [
    _trocar("formato", 2), _trocar("formato", 3.0), _trocar("formato", True), _trocar("metodo", "outro"), _trocar("a_mais", 1),
    _trocar("versao", "0" * 16),
    _trocar("parametros", {"confianca_minima": 0.6, "margem_minima": 0.05}), _trocar("parametros", [0.6, 0.05, 0.1]),
    _trocar("parametros", {"confianca_minima": 0.01, "margem_minima": 0.05, "peso_da_posicao": 0.1}),
    *(_trocar(lista, valor) for lista in ("itens", "catalogo", "rotulos") for valor in ([], {}, None, "caneta", [None])),
    _primeiro(["caneta", "7510"], "catalogo"), _primeiro(["Caneta", 7510], "catalogo"), _primeiro(["caneta  mesa", 7510], "catalogo"),
    _primeiro("Material", "rotulos"), _primeiro("cor tinta", "rotulos"), _primeiro(7510, "rotulos"),
    *(_lista(lista, mudar) for lista in ("itens", "catalogo", "rotulos")
      for mudar in (lambda linhas: linhas[::-1], lambda linhas: linhas[:-1], lambda linhas: [linhas[0], *linhas])),
    _primeiro(["caneta", "7510"]), _primeiro(["caneta", True]), _primeiro(["Caneta", 7510]), _primeiro(["caneta 123", 7510]), _primeiro(["", 7510]),
    _primeiro(["caneta  azul", 7510]), _primeiro(["caneta caneta", 7510]), _primeiro(["caneta"]), _primeiro("caneta"), _primeiro([7510, "caneta"]),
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


@pytest.mark.parametrize("catalogo,rotulos", [
    ([(("caneta", "caneta"), CANETA)], []), ([(("Caneta",), CANETA)], []), ([(("caneta-mesa",), CANETA)], []), ([], ["cor tinta"]),
    ([], ["Material"]), ([], ["m2"]), ([], ["para"])])
def test_nome_e_rotulo_nao_normalizados_sao_recusados_mesmo_com_a_versao_refeita(tmp_path, catalogo, rotulos):
    modelo = c.Modelo([(("caneta",), PNEU)], PARAMETROS, catalogo, rotulos)
    (tmp_path / "modelo.json").write_text(modelo.texto(), encoding="utf-8")
    with pytest.raises(c.ModeloInvalido, match="não foi normalizado"):
        c.carregar(tmp_path / "modelo.json")


def test_campo_repetido_no_arquivo_e_recusado(modelo, tmp_path):
    (tmp_path / "modelo.json").write_text(modelo.texto().replace('{"formato": 3,', '{"formato": 3, "formato": 3,'), encoding="utf-8")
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
        CANETA, "inferido", c.CONSULTA, modelo.versao)
    assert (anotado["confianca"], anotado["motivo"], anotado["nome_no_catalogo"]) == (1.0, None, "caneta esferografica")


def test_anotacao_diz_de_que_metodo_veio(modelo):
    """Consulta e semelhança acertam em proporções diferentes, e quem usa o resultado precisa poder separar as duas."""
    def metodo_e_nome(texto):
        anotado = c.anotar({"descricao": texto}, modelo)
        return anotado["classe_inferida"], anotado["metodo"], anotado["nome_no_catalogo"]
    assert metodo_e_nome("Caneta esferográfica, azul") == (CANETA, c.CONSULTA, "caneta esferografica")
    assert metodo_e_nome("Esferográfica caneta, material plástico") == (CANETA, c.SEMELHANCA, None)
    assert metodo_e_nome("trator agrícola") == (None, c.SEMELHANCA, None)
    assert metodo_e_nome("") == (None, None, None)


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
    registro = {"descricao": "Esferográfica caneta plástico"}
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

def previsao(informada, candidatas, compra="c1", consultada=None):
    return m19.Previsao(informada, tuple(candidatas), compra, consultada)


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


def test_as_tres_regras_nos_mesmos_itens():
    previsoes = [previsao(1, [(2, 0.9)], consultada=1), previsao(1, [(1, 0.9)]), previsao(1, [(1, 0.2)]), previsao(1, [(1, 0.9)], consultada=2)]
    contas = {regra: m19.desempenho(previsoes, 0.5, 0.05, regra) for regra in m19.REGRAS}
    assert [(contas[regra]["inferidos"], contas[regra]["acertos"]) for regra in (m19.SO_CONSULTA, m19.SO_SEMELHANCA, m19.COMBINADA)] == [
        (2, 1), (3, 2), (3, 2)]
    # Na combinada a consulta vem primeiro, certa ou errada; a semelhança só decide o que ela deixou.
    assert [classe for _, classe in m19._decisoes(previsoes, 0.5, 0.05)] == [1, 1, None, 2]


def test_comparacao_separa_o_que_cada_passo_decidiu(modelo):
    itens_do_teste = [{"compra": f"c{n}", "classe": classe, "texto": texto} for n, (classe, texto) in enumerate([
        (CANETA, "Caneta esferográfica, azul"), (CANETA, "Esferográfica caneta plástico"), (LEITE, "Caneta esferográfica, preta"),
        (LEITE, "trator"), (PAPEL, "Suporte, metal")])]
    contas = m19.comparar({m19.SO_CONSULTA: modelo, m19.SO_SEMELHANCA: modelo, m19.COMBINADA: modelo}, itens_do_teste, lambda item: item["texto"])
    assert [(contas[regra]["inferidos"], contas[regra]["acertos"]) for regra in (m19.SO_CONSULTA, m19.COMBINADA)] == [(2, 1), (3, 2)]
    resto = contas["semelhanca_onde_a_consulta_nao_responde"]
    assert (resto["itens"], resto["inferidos"], resto["acertos"]) == (3, 1, 1)  # o nome de duas classes não conta como consulta


def test_o_limite_e_escolhido_para_a_regra_que_vai_ser_usada():
    """A consulta soma acertos e erros aos da semelhança, e o limite bom para uma sozinha pode não bastar para as duas."""
    previsoes = {"texto": [previsao(1, [(1, 0.9)])] * 18 + [previsao(1, [(2, 0.6)])] + [previsao(1, [(1, 0.1)], consultada=2)]}
    sozinha = m19.melhor_limite(previsoes, 0.94, (0.5, 0.7), (0.01,), m19.SO_SEMELHANCA)
    combinada = m19.melhor_limite(previsoes, 0.94, (0.5, 0.7), (0.01,))
    assert (sozinha["confianca_minima"], combinada["confianca_minima"]) == (0.5, 0.7)


def test_consulta_exata_e_solta(modelo):
    lista = [{"compra": "c1", "classe": classe, "formas": dict.fromkeys(m19.FORMAS, texto)} for classe, texto in (
        (CANETA, "Caneta esferográfica, azul"), (PAPEL, "Caneta esferográfica para quadro"), (PAPEL, "Quadro"))]
    contas = m19.consulta_exata_e_solta(modelo, lista)["texto longo"]
    assert {nome: (conta["inferidos"], conta["acertos"]) for nome, conta in contas.items()} == {
        "exata": (1, 1), "solta": (2, 1), "so_a_solta_responde": (1, 0)}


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
    # Fica a pontuação: sem ela, a consulta nunca erraria aqui, e o teste pareceria melhor do que é.
    assert texto == "ORIGEM: DE VACA, TEOR GORDURA: INTEGRAL"


@pytest.mark.parametrize("texto,nome,resto", [
    ("PORTA P/ BANHEIRO 2 FOLHAS, COR: AZUL", "PORTA P/ BANHEIRO 2 FOLHAS", "COR: AZUL"),
    ("VITAMINA B12 - DOSAGEM: 5 MG", "VITAMINA B12", "DOSAGEM: 5 MG"),
    ("CAFÉ COM LEITE, PACOTE COM 2", "CAFÉ COM LEITE", "PACOTE COM 2"), ("LEITE EM PÓ", "LEITE EM PÓ", "")])
def test_nada_do_nome_sobra_no_comeco(texto, nome, resto):
    """Um "EM" ou um "2" que sobrasse na frente impediria a consulta, e esconderia o erro que ela cometeria ali."""
    assert m19.sem_o_nome(texto, nome) == resto


def test_consulta_solta_nao_olha_o_que_vem_depois():
    nomes = c.treinar([], [*CATALOGO, ("PNEU", 9999), ("PAPEL A4", PAPEL)], PARAMETROS).classes_do_nome
    assert m19.pela_consulta_solta("Pneu veículo automotivo, aro 13", nomes) == PNEU  # vale o nome mais longo
    assert m19.pela_consulta_solta("Pneu de bicicleta", nomes) == 9999
    assert m19.pela_consulta_solta("Suporte de mesa", nomes) is None  # duas classes
    assert m19.pela_consulta_solta("Aro para pneu", nomes) is None and m19.pela_consulta_solta("", nomes) is None
    # Fora o fim do nome, as duas consultas leem o texto do mesmo jeito: senão a comparação mediria duas coisas.
    assert m19.pela_consulta_solta("Papel A4 branco", nomes) == PAPEL and m19.pela_consulta_solta("Papel A3 branco", nomes) is None


@pytest.mark.parametrize("codigo,informado", [(None, False), ("", False), ("  ", False), ("261000", True), (261000, True), (" 261000 ", True), (0, True), ("0", True), ("²", True),
                                              ("26-1", True)])
def test_item_de_outro_sistema_com_codigo_fica_fora_dos_sem_codigo(monkeypatch, codigo, informado):
    itens = [{"materialOuServico": tipo, "descricao": "Caneta", "numeroItem": n, "unidadeMedida": "UN", "catalogoCodigoItem": valor}
             for n, (tipo, valor) in enumerate([("M", codigo), ("M", None), ("S", None)], 1)]
    fontes = [({"numeroControlePNCP": "a", "usuarioNome": "Outro"}, itens),
              ({"numeroControlePNCP": "b", "usuarioNome": m19.m08.ORIGEM_COMPRAS}, itens)]
    monkeypatch.setattr(m19.m08, "dias_da_medicao", lambda: [])
    monkeypatch.setattr(m19.m08, "amostra_de_contratacoes", lambda m, dias: ([], [], {}, {}))
    monkeypatch.setattr(m19.m08, "itens_das_sorteadas", lambda m, unicos: fontes)
    sem_codigo, com_classe, com_codigo = m19.itens_de_outros_sistemas(None, {261000: CANETA})
    assert [item["numero"] for item in sem_codigo] == ([2] if informado else [1, 2]) and com_codigo == informado
    assert [item["classe"] for item in com_classe] == ([CANETA] if str(codigo).strip() == "261000" else [])


# ---------- conferência à mão ----------

NOMES = {PNEU: "PNEUS", PAPEL: "PAPÉIS", CANETA: "ARTIGOS PARA ESCRITÓRIO", LEITE: "LATICÍNIOS"}


class MedicaoFalsa:
    def __init__(self, status, corpo=b""):
        self.status, self.corpo = status, corpo

    def obter(self, base, parametros=None):
        return Resposta(url=base, status=self.status, corpo=self.corpo, coletado_em="2026-11-25T00:00:00Z", do_cache=True)


@pytest.fixture
def pesquisa(monkeypatch):
    """Um registro sorteado da pesquisa de preços, que a medição procura no módulo de contratações."""
    registro = {"idCompraItem": "0700140590042202500001", "codigoClasse": CANETA}
    monkeypatch.setattr(m19.m16, "ler_registros", lambda m: {"registros": {1: registro}})
    monkeypatch.setattr(m19.m13, "populacao", lambda m: [])
    monkeypatch.setattr(m19.m13, "sortear", lambda populacao, multiplo: [{"registro": registro}])
    return registro["idCompraItem"]


def test_item_sem_codigo_da_pesquisa_ganha_a_classe_dela(pesquisa):
    bruto = {"idCompraItem": pesquisa, "codItemCatalogo": None, "idCompra": pesquisa[:-5], "numeroControlePNCPCompra": "a",
             "descricaoResumida": "Caneta"}
    achado, = m19.itens_achados_na_pesquisa(MedicaoFalsa(200, json.dumps({"resultado": [bruto]}).encode("utf-8")), [])
    assert (achado["id"], achado["classe"]) == (pesquisa, CANETA)


@pytest.mark.parametrize("status", [200, 204, 404])
def test_pesquisa_sem_item_no_modulo_nao_acha_nada(pesquisa, status):
    assert m19.itens_achados_na_pesquisa(MedicaoFalsa(status), []) == []


@pytest.mark.parametrize("status", [0, 429, 500, 503])
def test_falha_da_consulta_interrompe_a_medicao(pesquisa, status):
    with pytest.raises(RuntimeError, match=f"^Resposta {status} "):
        m19.itens_achados_na_pesquisa(MedicaoFalsa(status), [])


def material(numero, texto, compra="compra-a", codigo=None, unidade="UN"):
    return {"compra": compra, "numero": numero, "curta": texto, "unidade": unidade, "codigo_informado": codigo}


MATERIAIS = [material(1, "Caneta esferográfica, azul"), material(2, "Esferográfica caneta\n plástico; cor \"tinta\""), material(3, "Suporte"),
             material(1, "=SOMA(A1)", "compra-b"), material(2, "Pneu veículo automotivo", "compra-b", codigo="261000"), material(3, "", "compra-b")]


def planilha_de(modelo) -> list[dict[str, str]]:
    linhas = m19.linhas_da_planilha(MATERIAIS, modelo, NOMES)
    return [dict(zip(m19.COLUNAS, linha)) for linha in linhas]


def preencher(caminho, respostas, codificacao="utf-8-sig"):
    """Faz o que a pessoa faz na planilha: escreve a classe e grava de novo."""
    linhas = list(csv.DictReader(io.StringIO(caminho.read_text(encoding="utf-8-sig"), newline=""), delimiter=";"))
    for linha in linhas:
        linha.update(respostas.get(linha["item"], {}) if isinstance(respostas.get(linha["item"]), dict)
                     else {"classe_conferida": respostas.get(linha["item"], "")})
    saida = io.StringIO(newline="")
    escritor = csv.DictWriter(saida, m19.COLUNAS, delimiter=";")
    escritor.writeheader()
    escritor.writerows(linhas)
    caminho.write_bytes(saida.getvalue().encode(codificacao))


@pytest.fixture
def gravada(modelo, tmp_path):
    return m19.gravar_planilha(tmp_path / "nova" / "conferencia.csv", m19.linhas_da_planilha(MATERIAIS, modelo, NOMES))


def test_planilha_traz_a_sugestao_e_deixa_a_conferencia_vazia(modelo):
    linhas = {linha["item"]: linha for linha in planilha_de(modelo)}
    assert set(linhas) == {"compra-a#1", "compra-a#2", "compra-a#3", "compra-b#1", "compra-b#3"}  # o que tem código fica fora
    assert all(linha["classe_conferida"] == linha["observacao"] == "" and linha["versao_modelo"] == modelo.versao for linha in linhas.values())
    pela_consulta, pela_semelhanca, empate = (linhas[f"compra-a#{n}"] for n in (1, 2, 3))
    assert (pela_consulta["classe_sugerida"], pela_consulta["nome_da_classe_sugerida"], pela_consulta["confianca"], pela_consulta["metodo"],
            pela_consulta["nome_no_catalogo"]) == (str(CANETA), "ARTIGOS PARA ESCRITÓRIO", "1,0000", c.CONSULTA, "caneta esferografica")
    assert pela_semelhanca["metodo"] == c.SEMELHANCA and pela_semelhanca["descricao"] == 'Esferográfica caneta plástico; cor "tinta"'
    assert (empate["classe_sugerida"], empate["nome_da_classe_sugerida"], empate["motivo"]) == ("", "", c.EMPATE)
    assert linhas["compra-b#3"]["motivo"] == c.DESCRICAO_VAZIA


def test_planilha_sai_sempre_na_mesma_ordem_sorteada(modelo):
    muitos = [material(n, "Caneta esferográfica", f"compra-{n // 10:02d}") for n in range(100)]
    ordem = [linha[0] for linha in m19.linhas_da_planilha(muitos, modelo, NOMES)]
    assert ordem == [linha[0] for linha in m19.linhas_da_planilha(muitos[::-1], modelo, NOMES)] and sorted(ordem) != ordem
    assert len({item.split("#")[0] for item in ordem[:20]}) > 5  # o começo não é uma compra só


def test_arquivo_abre_na_planilha_e_nao_leva_formula(gravada):
    bruto = gravada.read_bytes()
    assert bruto.startswith(b"\xef\xbb\xbf") and bruto.decode("utf-8-sig").splitlines()[0] == ";".join(m19.COLUNAS)
    descricoes = {linha["item"]: linha["descricao"] for linha in csv.DictReader(io.StringIO(bruto.decode("utf-8-sig"), newline=""), delimiter=";")}
    assert descricoes["compra-b#1"] == "'=SOMA(A1)"


@pytest.mark.parametrize("onde", ["planilha.csv", "docs/planilha.csv", "build/planilha.csv", "dados/../docs/planilha.csv"])
def test_nao_grava_em_pasta_do_repositorio(modelo, onde):
    destino = m19.PASTA_DADOS.parent / onde
    with pytest.raises(m19.PlanilhaInvalida, match="pasta versionada"):
        m19.gravar_planilha(destino, [])
    assert not destino.exists()


@pytest.mark.parametrize("como", ["pasta", "arquivo"])
def test_nao_grava_em_outro_repositorio(tmp_path, como):
    """Numa cópia de trabalho, `.git` é um arquivo."""
    (tmp_path / ".git").mkdir() if como == "pasta" else (tmp_path / ".git").write_text("gitdir: x", encoding="utf-8")
    with pytest.raises(m19.PlanilhaInvalida, match="pasta versionada"):
        m19.conferir_destino(tmp_path / "a" / "b" / "planilha.csv")


def test_dados_serve_de_destino():
    destino = m19.PASTA_DADOS / "conferencia" / "um-nome-que-nao-existe.csv"
    assert m19.conferir_destino(destino) == destino.resolve()


def test_nao_apaga_conferencia_que_ja_existe(gravada, modelo):
    preencher(gravada, {"compra-a#1": str(CANETA)})
    antes = gravada.read_bytes()
    with pytest.raises(m19.PlanilhaInvalida, match="Já existe"):
        m19.gravar_planilha(gravada, m19.linhas_da_planilha(MATERIAIS, modelo, NOMES))
    assert gravada.read_bytes() == antes


@pytest.mark.parametrize("codificacao", ["utf-8-sig", "utf-8", "cp1252"])
def test_avaliacao_da_planilha_preenchida(gravada, codificacao):
    # A consulta acerta, a semelhança erra, o empate tem classe e ninguém a sugeriu, uma não dá para saber, uma ficou por conferir.
    preencher(gravada, {"compra-a#1": f" {CANETA} ", "compra-a#2": str(PAPEL), "compra-a#3": str(PAPEL), "compra-b#1": "?"}, codificacao)
    conta = m19.avaliar_planilha(m19.ler_planilha(gravada, set(NOMES)))
    assert (conta["linhas"], conta["por_conferir"], conta["sem_como_saber"], conta["sem_classe_que_sirva"]) == (5, 1, 1, 0)
    assert conta["resultado"] == {"compras": 1, "itens": 3, "inferidos": 2, "acertos": 1, "precisao": 0.5, "cobertura": 0.6667}
    assert (conta["por_metodo"][c.CONSULTA]["precisao"], conta["por_metodo"][c.SEMELHANCA]["precisao"]) == (1.0, 0.0)
    assert conta["trocas"] == [{"conferida": str(PAPEL), "sugerida": str(CANETA), "itens": 1}]


def test_zero_a_esquerda_e_a_mesma_classe(gravada):
    preencher(gravada, {"compra-a#1": f"0{CANETA}", "compra-a#2": f"0{PAPEL}"})
    conta = m19.avaliar_planilha(m19.ler_planilha(gravada, set(NOMES)))
    assert conta["resultado"]["acertos"] == 1 and conta["trocas"] == [{"conferida": str(PAPEL), "sugerida": str(CANETA), "itens": 1}]


def test_sugestao_onde_nenhuma_classe_serve_e_erro(gravada):
    preencher(gravada, {"compra-a#1": "Nenhuma", "compra-a#3": "nenhuma"})
    conta = m19.avaliar_planilha(m19.ler_planilha(gravada, set(NOMES)))
    assert conta["sem_classe_que_sirva"] == 2 and (conta["resultado"]["inferidos"], conta["resultado"]["acertos"]) == (1, 0)


def test_planilha_ainda_vazia_nao_inventa_precisao(gravada):
    conta = m19.avaliar_planilha(m19.ler_planilha(gravada, set(NOMES)))
    assert conta["por_conferir"] == 5 and (conta["resultado"]["itens"], conta["resultado"]["precisao"]) == (0, None)


@pytest.mark.parametrize("resposta,mensagem", [
    ("1234", "classe_conferida da linha"), ("caneta segredo", "classe_conferida da linha"), ("7510.0", "classe_conferida da linha"),
    ({"classe_sugerida": "99"}, "classe_sugerida da linha"), ({"metodo": "segredo"}, "método ou a versão"),
    ({"versao_modelo": "segredo"}, "método ou a versão"), ({"item": ""}, "vazio ou repetido"), ({"item": "compra-a#2"}, "vazio ou repetido")])
def test_planilha_com_valor_estranho_e_recusada_sem_mostrar_o_conteudo(gravada, resposta, mensagem):
    preencher(gravada, {"compra-a#1": resposta})
    with pytest.raises(m19.PlanilhaInvalida, match=mensagem) as erro:
        m19.ler_planilha(gravada, set(NOMES))
    assert "segredo" not in str(erro.value) and "aneta" not in str(erro.value)


@pytest.mark.parametrize("conteudo", [b"", b"item,descricao\n1,2\n", b"item;descricao\n1;2\n"])
def test_arquivo_que_nao_e_a_planilha_e_recusado(tmp_path, conteudo):
    (tmp_path / "x.csv").write_bytes(conteudo)
    with pytest.raises(m19.PlanilhaInvalida, match="colunas esperadas"):
        m19.ler_planilha(tmp_path / "x.csv", set(NOMES))
    with pytest.raises(m19.PlanilhaInvalida, match="não pôde ser lida"):
        m19.ler_planilha(tmp_path / "nada.csv", set(NOMES))


def test_destino_ruim_para_antes_de_ler_qualquer_coisa(monkeypatch, capsys):
    monkeypatch.setattr(m19.m16, "medicao_sem_rede", lambda: pytest.fail("leu a base antes de conferir o destino"))
    assert m19.main(["planilha", "--saida", str(m19.PASTA_DADOS.parent / "docs" / "x.csv")]) == 1
    assert "pasta versionada" in capsys.readouterr().err


def test_linha_de_comando(modelo, tmp_path, monkeypatch, capsys):
    """De ponta a ponta com dados fictícios: grava, recusa gravar por cima, lê e não mostra descrição nenhuma."""
    monkeypatch.setattr(m19.m16, "medicao_sem_rede", lambda: None)
    monkeypatch.setattr(m19, "itens_de_outros_sistemas", lambda m, classes: (MATERIAIS, [], 1))
    monkeypatch.setattr(m19, "ler_catalogo", lambda m: ([], NOMES))
    monkeypatch.setattr(m19, "MODELO", tmp_path / "modelo.json")
    destino = tmp_path / "conferencia.csv"
    assert m19.main(["planilha", "--saida", str(destino)]) == 1 and "não pôde ser lido" in capsys.readouterr().err  # falta o modelo
    c.gravar(modelo, tmp_path / "modelo.json")
    assert m19.main(["planilha", "--saida", str(destino)]) == 0 and destino.is_file()
    assert m19.main(["planilha", "--saida", str(destino)]) == 1
    preencher(destino, {"compra-a#1": str(CANETA)})
    assert m19.main(["avaliar", str(destino)]) == 0
    tela = capsys.readouterr()
    assert '"acertos": 1' in tela.out and "Já existe" in tela.err
    assert not any(palavra in tela.out + tela.err for palavra in ("esferográfica", "SOMA", "plástico"))
