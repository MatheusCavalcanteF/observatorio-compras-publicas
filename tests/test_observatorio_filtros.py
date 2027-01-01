"""Filtros no JSON publicado e indicadores calculados pelo navegador, com preços fictícios."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from observatorio import exportar, orgaos, site
from tests.test_observatorio_orgaos import A, ORGAO, VINTE, cadastro, carga, compras, pares_de, publicar


def filtros(pasta: Path, registros):
    rodada = publicar(pasta, carga(registros, A), cadastro())
    return json.loads((rodada.site / "dados/pdm/500.json").read_text(encoding="utf-8"))["filtros"]


def test_exporta_todos_os_precos_em_ordem_sem_misturar_embalagens_ou_incluir_fornecedor(tmp_path):
    registros = compras(ORGAO, 1, VINTE) + compras("070014", 101, [5], quantidade=None, dataCompra=None)
    registros += compras(ORGAO, 102, [70], capacidadeUnidadeFornecimento=10)
    registros += compras(ORGAO, 103, [90], criterioJulgamento="D")
    pequena, grande = filtros(tmp_path, registros)
    assert pequena[:2] == [100, "CX 10 UN"] and len(pequena[2]) == 1
    assert grande[:2] == [100, "CX 50 UN"]
    assert grande[2][0] == [5, "PA", None, None, "070014", "F", "PA"]
    assert [linha[0] for linha in grande[2]] == [5, *VINTE]
    assert all(len(linha) == 7 for linha in grande[2])


def test_uf_da_compra_e_local_mais_recente_da_compradora_sao_distintos(tmp_path):
    registros = compras(ORGAO, 1, [5], estado="PA", dataCompra="2025-01-01")
    registros += compras(ORGAO, 2, [10], estado="SP", dataCompra="2026-01-01", codigoItemCatalogo=101)
    registros += compras("123", 3, [15], esfera="texto")
    antigos, novos = filtros(tmp_path, registros)
    assert antigos[2][0][1:] == ["PA", "2025-01-01", 100, ORGAO, "F", "SP"]
    assert antigos[2][1][4:] == [-1, -2, "PA"]
    assert novos[2][0][1] == "SP"


@pytest.fixture(scope="module")
def exemplo(tmp_path_factory):
    data = "2026-03-01"
    registros = compras(ORGAO, 1, VINTE, dataCompra=data) + pares_de(5, dataCompra=data)
    registros += compras("300001", 2001, [50], quantidade=None, dataCompra=data, estado="SP")
    registros += compras("300002", 2002, [90], quantidade=200, dataCompra=None, estado="SP")
    registros += compras("300003", 2003, [100], quantidade=0, dataCompra=data, estado="SP")
    return filtros(tmp_path_factory.mktemp("recorte"), registros)[0][2]


def indicadores(linhas, **opcoes):
    node = shutil.which("node")
    if not node:
        pytest.skip("O teste do código do navegador exige Node")
    js = (site.ESTATICOS / "filtros.js").read_text(encoding="utf-8")
    campos = dict.fromkeys(["regiao", "de", "ate", "minimo", "maximo", "orgao"], "")
    limites = {"faixa": orgaos.FAIXA_MAXIMA, "quartis": exportar.MINIMO_PARA_QUARTIS, "pares": orgaos.MINIMO_DE_PARES, "precos": orgaos.MINIMO_DE_PRECOS_DOS_PARES}
    args = json.dumps([linhas, {**campos, **opcoes}, limites])
    saida = subprocess.run([node, "-"], input=js + f"\nconsole.log(indicadores(...{args}));",
                           encoding="utf-8", capture_output=True, check=True)
    return " ".join(saida.stdout.split())


@pytest.mark.parametrize("opcoes, trecho", [
    ({}, "Preços no recorte: 33. Mediana: R$ 30,00"),
    ({"regiao": "ES MG RJ SP"}, "Preços no recorte: 3. Mediana: R$ 90,00"),
    ({"regiao": "ES MG RJ SP", "minimo": "0"}, "Preços no recorte: 2. Mediana: R$ 95,00"),
    ({"regiao": "SP", "maximo": "0"}, "Preços no recorte: 1. Mediana: R$ 100,00"),
    ({"regiao": "SP", "ate": "2026-03-01"}, "Preços no recorte: 2. Mediana: R$ 75,00"),
    ({"regiao": "PA", "minimo": "100.01"}, "Nenhum preço"),
    ({"regiao": "PR RS SC"}, "Nenhum preço"),
    ({"minimo": "2", "maximo": "1"}, "ordem dos limites"),
    ({"de": "2026-04-01", "ate": "2026-03-31"}, "ordem dos limites"),
    ({"regiao": "SP", "orgao": ORGAO}, "não tem preços comparáveis"),
])
def test_limites_ausencias_e_recortes_vazios(exemplo, opcoes, trecho):
    assert trecho in indicadores(exemplo, **opcoes)


def test_quartis_interpolados_so_quando_ha_precos_suficientes(exemplo):
    linhas = [[p, *exemplo[0][1:]] for p in (1, 2, 3, 4, 5, 6)]
    assert "Metade dos preços fica entre R$ 2,25 e R$ 4,75" in indicadores(linhas)
    assert "Metade" not in indicadores(linhas[:4])


def test_pares_no_limite_excluem_a_propria_unidade_e_respeitam_todos_os_filtros(exemplo):
    opcoes = dict(orgao=ORGAO, regiao="AC AM AP PA RO RR TO", de="2026-03-01", ate="2026-03-01", minimo="100", maximo="100")
    resumo = indicadores(exemplo, **opcoes)
    assert "Preços no recorte: 30" in resumo and "Mediana do órgão (20): R$ 30,00" in resumo
    assert "mesma UF dentro do recorte: R$ 15,00 (5 órgãos, 10 preços)" in resumo
    assert "Sem pares suficientes" in indicadores(exemplo[1:], **opcoes)
    sem_quinto = [l for l in exemplo if l[4] != "200004"]
    assert "Sem pares suficientes" in indicadores(sem_quinto * 2, **opcoes)


@pytest.mark.parametrize("esfera, uf, esperado", [
    ("F", "SP", "no Brasil dentro do recorte"), ("M", "PA", "Sem pares suficientes"),
    ("F", "EX", "Sem pares suficientes"), (None, "PA", "Sem pares suficientes"),
])
def test_ampliacao_para_o_brasil_dentro_do_recorte(exemplo, esfera, uf, esperado):
    linhas = [[*l[:5], esfera, uf] if l[4] == "200004" else l for l in exemplo]
    assert esperado in indicadores(linhas, orgao=ORGAO, regiao="PA")

def test_quantil_do_recorte_tem_a_mesma_precisao_da_tabela():
    node = shutil.which("node")
    if not node:
        pytest.skip("O teste do código do navegador exige Node")
    grupos = [[c / 100, (c + 1) / 100] for c in range(1000, 1100)]
    grupos += [[0.123456], [0.12505], [0.000023], [0.00000001], [1.125], [1e16], [1.125e15], [1.135e15], [0.0078125]]
    grupos += [[1.234e25], [1.005e25], [1.245e25], [1.235e25], [1.234e35], [9.995e25]]
    grupos += [[c / 100, 10.11, 10.12, 10.13, 10.14, 10.15] for c in range(1000, 1011)]
    js = (site.ESTATICOS / "filtros.js").read_text(encoding="utf-8")
    js += f"\nfor (const g of {json.dumps(grupos)}) {{\n"
    js += "  for (const p of g.length < 5 ? [0.5] : [0.25, 0.5, 0.75]) console.log(quantil(g.map(v => [v]), p));\n}"
    saida = subprocess.run([node, "-"], input=js, encoding="utf-8", capture_output=True, check=True)
    esperado = []
    for grupo in grupos:
        resumo = exportar._resumo_dos_precos(grupo)
        esperado.extend(site.preco(resumo[k]) for k in ("q1", "mediana", "q3") if resumo[k] is not None)
    assert [" ".join(linha.split()) for linha in saida.stdout.splitlines()] == esperado


@pytest.mark.parametrize("esfera", ["F", "fora do domínio"])
def test_codigo_irregular_conta_como_um_par_sem_expor_identificador(tmp_path, esfera):
    registros = compras(ORGAO, 1, VINTE) + pares_de(4, (5, 99)) + compras("12345", 2001, [5, 99])
    linhas = filtros(tmp_path, [{**r, "esfera": esfera} for r in registros])[0][2]
    assert "fora do domínio" not in json.dumps(linhas, ensure_ascii=False)
    ocultos = [l[4] for l in linhas if isinstance(l[4], int)]
    assert len(ocultos) == 2 and ocultos[0] == ocultos[1] < 0
    assert "12345" not in json.dumps(linhas)
    resumo = indicadores(linhas, orgao=ORGAO)
    assert "R$ 52,00 (5 órgãos, 10 preços)" in resumo and "variam muito" in resumo


# ---------- carga dos filtros no navegador ----------

PAINEL_DE_MENTIRA = """
const lista = () => ({opcoes: [], selectedIndex: -1, replaceChildren(...o) { this.opcoes = o; this.selectedIndex = o.length ? 0 : -1; }});
globalThis.Option = function (texto) { this.texto = texto; };
const campos = {procura: {value: ""}, produto: lista(), unidade: lista(), orgao: lista()};
globalThis.FormData = function () {
  const {opcoes, selectedIndex} = campos.orgao, orgao = selectedIndex > 0 ? opcoes[selectedIndex].texto : "";
  return Object.entries({regiao: "", de: "", ate: "", minimo: "", maximo: "", orgao});
};
const form = Object.assign(new EventTarget(), {hidden: true, elements: campos, checkValidity: () => true});
const saida = {textContent: "Carregando preços…"}, escolhido = {textContent: ""};
const painel = Object.assign(new EventTarget(), {
  hidden: true, open: false, dataset: {pdm: "500", quartis: "5", pares: "5", precos: "10", faixa: "5"},
  querySelector: seletor => ({form, "#escolhido": escolhido})[seletor] || saida,
});
globalThis.document = {querySelectorAll: () => [painel]};
const avisos = [];  // o que estava escrito na hora de cada pedido
globalThis.fetch = async () => {
  avisos.push(saida.textContent);
  const [status, corpo] = RESPOSTAS.shift();
  if (!status) throw new TypeError("rede indisponível");
  return {ok: status === 200, json: async () => corpo};
};
"""
# Os movimentos de um passo acontecem com a resposta ainda pendente. O estado é anotado depois que ela chega. O movimento é abrir ou
# fechar o painel, [campo, valor], como quem digita ou escolhe, ou "limpar".
MOVER_E_MOSTRAR = """
function mexer([campo, valor]) {
  campos[campo][campo === "procura" ? "value" : "selectedIndex"] = valor;
  form.dispatchEvent(Object.defineProperty(new Event("input"), "target", {value: campos[campo]}));
}
(async () => {
  const estados = [];
  for (const passo of PASSOS) {
    for (const movimento of passo) {
      if (Array.isArray(movimento)) mexer(movimento);
      else if (movimento === "limpar") { campos.procura.value = ""; form.dispatchEvent(new Event("reset")); }
      else { painel.open = movimento; painel.dispatchEvent(new Event("toggle")); }
    }
    await new Promise(pronto => setTimeout(pronto, 5));
    const textos = nome => campos[nome].opcoes.map(o => o.texto);
    estados.push({pedidos: avisos.length, escondido: form.hidden, saida: saida.textContent, escolhido: escolhido.textContent,
                  produtos: textos("produto"), unidades: textos("unidade"), orgaos: textos("orgao"),
                  parado: campos.produto.disabled, produto: campos.produto.selectedIndex});
  }
  console.log(JSON.stringify({estados, avisos}));
})();
"""
ABRIR, FECHAR = True, False
LINHA = [10, "PA", "2026-03-01", 100, ORGAO, "F", "PA"]
def material(filtros, descricoes=None, patamares=None) -> dict:
    """O JSON do material só com o que o painel lê."""
    unidades = {}
    for codigo, unidade, _ in filtros:
        unidades.setdefault(codigo, []).append({"unidade": unidade, **({"patamares": patamares} if patamares else {})})
    return {"nome": "PNEU", "filtros": filtros,
            "codigos": [{"codigo": codigo, "descricao": (descricoes or {}).get(codigo), "unidades": dele} for codigo, dele in unidades.items()]}


CERTA = [200, material([[100, "CX 50 UN", [LINHA]], [101, "UN", [LINHA]]])]
PRODUTOS = ["100 (1 preço)", "101 (1 preço)"]


def mover_painel(respostas: list, passos: list[list[bool]]) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("O teste do código do navegador exige Node")
    js = f"const RESPOSTAS = {json.dumps(respostas)}, PASSOS = {json.dumps(passos)};\n{PAINEL_DE_MENTIRA}"
    js += (site.ESTATICOS / "filtros.js").read_text(encoding="utf-8") + MOVER_E_MOSTRAR
    return json.loads(subprocess.run([node, "-"], input=js, encoding="utf-8", capture_output=True, check=True).stdout)


@pytest.mark.parametrize("falha", [
    [0, None], [500, None], [200, {"filtros": []}], [200, {}], [200, {"filtros": "texto"}],
    [200, {**CERTA[1], "filtros": [[100, "CX 50 UN", [LINHA]], None]}], [200, {"filtros": CERTA[1]["filtros"]}],
], ids=["rede", "http-500", "vazio", "sem-filtros", "nao-e-lista", "quebra-no-meio", "sem-codigos"])
def test_falha_ao_carregar_filtros_permite_tentar_de_novo(falha):
    resultado = mover_painel([falha, CERTA], [[ABRIR], [FECHAR], [ABRIR], [FECHAR, ABRIR]])
    falhou, fechado, carregado, reaberto = resultado["estados"]
    assert (falhou["pedidos"], falhou["escondido"]) == (1, True)
    assert "Não foi possível carregar os filtros" in falhou["saida"]
    assert fechado == falhou
    assert (carregado["pedidos"], carregado["escondido"], carregado["produtos"]) == (2, False, PRODUTOS)
    assert "Preços no recorte: 1." in carregado["saida"]
    assert reaberto == carregado
    assert "Não foi possível" not in resultado["avisos"][1]  # o erro anterior some enquanto a nova tentativa espera


def test_reabrir_com_a_resposta_pendente_nao_repete_o_pedido_nem_as_opcoes():
    estado, = mover_painel([CERTA, CERTA], [[ABRIR, FECHAR, ABRIR]])["estados"]
    assert (estado["pedidos"], estado["escondido"], estado["produtos"]) == (1, False, PRODUTOS)


# ---------- escolha do produto e da unidade ----------

DESCRICOES = {100: "PNEU, NOME: PNEU - VEICULO", 200: "PNEU, MATERIAL CARCAÇA: LONA AÇO , LARGURA: 10 CM, DIMENSÕES: 175/70 R13",
              300: "PNEU, MATERIAL CARCAÇA: LONA NÁILON , DIMENSÕES: 275/80 R22,5"}
OUTRA = [20, "SP", "2026-03-01", 100, "300001", "E", "SP"]
PNEUS = [200, material([[100, "SEM UNIDADE", [LINHA]], [200, "JG", [LINHA]], [200, "UN", [LINHA, OUTRA, OUTRA]], [300, "UN", [OUTRA, OUTRA]]],
                       DESCRICOES)]


def test_comeca_pelo_produto_e_pela_unidade_com_mais_precos_e_mostra_a_descricao():
    estado, = mover_painel([PNEUS], [[ABRIR]])["estados"]
    assert estado["produtos"] == ["200 (4 preços): LONA AÇO, 10 CM, 175/70 R13", "300 (2 preços): LONA NÁILON, 275/80 R22,5",
                                  "100 (1 preço): PNEU - VEICULO"]
    assert estado["unidades"] == ["UN (3 preços)", "JG (1 preço)"] and estado["orgaos"] == ["Sem comparação", ORGAO, "300001"]
    assert estado["escolhido"] == f"Escolhido: {DESCRICOES[200]}. Unidade: UN." and "Preços no recorte: 3." in estado["saida"]


def test_trocar_produto_e_unidade_refaz_as_listas_que_dependem_deles():
    _, unidade, produto = mover_painel([PNEUS], [[ABRIR], [["unidade", 1]], [["orgao", 1], ["produto", 1]]])["estados"]
    assert "Unidade: JG." in unidade["escolhido"] and "Preços no recorte: 1." in unidade["saida"]
    assert unidade["orgaos"] == ["Sem comparação", ORGAO]
    assert produto["unidades"] == ["UN (2 preços)"] and produto["orgaos"] == ["Sem comparação", "300001"]
    assert "Preços no recorte: 2." in produto["saida"] and "Mediana do órgão" not in produto["saida"]


def test_procura_por_palavras_sem_acento_ou_pelo_codigo():
    estados = mover_painel([PNEUS], [[ABRIR], [["procura", "nailon 275/80"]], [["procura", "100"]], [["procura", " "]]])["estados"]
    assert [[produto[:3] for produto in estado["produtos"]] for estado in estados] == [["200", "300", "100"], ["300"], ["100"], ["200", "300", "100"]]
    assert "Escolhido: PNEU, MATERIAL CARCAÇA: LONA NÁILON" in estados[1]["escolhido"] and "Preços no recorte: 2." in estados[1]["saida"]
    assert estados[3]["produto"] == 2 and "VEICULO" in estados[3]["escolhido"]  # apagar a procura não troca o que estava escolhido


def test_procura_sem_resultado_explica_e_limpar_recomeca():
    antes, vazio, limpo = mover_painel([PNEUS], [[ABRIR], [["procura", "bicicleta"]], ["limpar"]])["estados"]
    assert vazio["produtos"] == vazio["unidades"] == vazio["orgaos"] == [] and vazio["parado"] is True and vazio["escolhido"] == ""
    assert vazio["saida"].startswith("Nenhum produto com esse texto.")
    assert limpo == antes and antes["parado"] is False


def test_painel_avisa_dos_dois_patamares_do_grupo():
    dois = {"corte": 24, "baixo": {"precos": 1055, "mediana": 0.64}, "alto": {"precos": 468, "mediana": 26.985}}
    estado, = mover_painel([[200, material([[100, "UN", [LINHA]]], patamares=dois)]], [[ABRIR]])["estados"]
    texto = " ".join(estado["escolhido"].split())
    assert texto == ("Escolhido: código 100. Unidade: UN. Este grupo tem dois patamares de preço: 1.055 preços em torno de R$ 0,64 e 468 em torno "
                     "de R$ 26,98. A mediana pode juntar os dois.")


def test_recorte_com_faixa_larga_avisa(exemplo):
    def resumo(valores):
        return indicadores([[valor, *exemplo[0][1:]] for valor in valores])
    assert "A faixa é larga" in resumo([1, 1, 2, 9, 9]) and "A faixa é larga" not in resumo([1, 1, 2, 5, 5])
    assert "A faixa é larga" not in resumo([1, 1, 9, 9])  # sem quartis
