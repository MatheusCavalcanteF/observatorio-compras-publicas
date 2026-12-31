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
const lista = () => ({opcoes: [], add(o) { this.opcoes.push(o); }, replaceChildren(...o) { this.opcoes = o; },
                      get selectedIndex() { return this.opcoes.length ? 0 : -1; }});
globalThis.Option = function (texto) { this.texto = texto; };
globalThis.FormData = function () {
  return Object.entries({regiao: "", de: "", ate: "", minimo: "", maximo: "", orgao: ""});
};
const form = Object.assign(new EventTarget(), {hidden: true, elements: {grupo: lista(), orgao: lista()}, checkValidity: () => true});
const saida = {textContent: "Carregando preços…"};
const painel = Object.assign(new EventTarget(), {
  hidden: true, open: false, dataset: {pdm: "500", quartis: "5", pares: "5", precos: "10", faixa: "5"},
  querySelector: seletor => seletor === "form" ? form : saida,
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
# Os movimentos de um passo acontecem com a resposta ainda pendente. O estado é anotado depois que ela chega.
MOVER_E_MOSTRAR = """
(async () => {
  const estados = [];
  for (const passo of PASSOS) {
    for (const aberto of passo) { painel.open = aberto; painel.dispatchEvent(new Event("toggle")); }
    await new Promise(setImmediate);
    estados.push({pedidos: avisos.length, escondido: form.hidden, saida: saida.textContent,
                  grupos: form.elements.grupo.opcoes.map(o => o.texto)});
  }
  console.log(JSON.stringify({estados, avisos}));
})();
"""
ABRIR, FECHAR = True, False
LINHA = [10, "PA", "2026-03-01", 100, ORGAO, "F", "PA"]
CERTA = [200, {"filtros": [[100, "CX 50 UN", [LINHA]], [101, "UN", [LINHA]]]}]
GRUPOS = ["100 · CX 50 UN", "101 · UN"]


def mover_painel(respostas: list, passos: list[list[bool]]) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("O teste do código do navegador exige Node")
    js = f"const RESPOSTAS = {json.dumps(respostas)}, PASSOS = {json.dumps(passos)};\n{PAINEL_DE_MENTIRA}"
    js += (site.ESTATICOS / "filtros.js").read_text(encoding="utf-8") + MOVER_E_MOSTRAR
    return json.loads(subprocess.run([node, "-"], input=js, encoding="utf-8", capture_output=True, check=True).stdout)


@pytest.mark.parametrize("falha", [
    [0, None], [500, None], [200, {"filtros": []}], [200, {}], [200, {"filtros": "texto"}],
    [200, {"filtros": [[100, "CX 50 UN", [LINHA]], None]}],
], ids=["rede", "http-500", "vazio", "sem-filtros", "nao-e-lista", "quebra-no-meio"])
def test_falha_ao_carregar_filtros_permite_tentar_de_novo(falha):
    resultado = mover_painel([falha, CERTA], [[ABRIR], [FECHAR], [ABRIR], [FECHAR, ABRIR]])
    falhou, fechado, carregado, reaberto = resultado["estados"]
    assert (falhou["pedidos"], falhou["escondido"]) == (1, True)
    assert "Não foi possível carregar os filtros" in falhou["saida"]
    assert fechado == falhou
    assert (carregado["pedidos"], carregado["escondido"], carregado["grupos"]) == (2, False, GRUPOS)
    assert "Preços no recorte: 1." in carregado["saida"]
    assert reaberto == carregado
    assert "Não foi possível" not in resultado["avisos"][1]  # o erro anterior some enquanto a nova tentativa espera


def test_reabrir_com_a_resposta_pendente_nao_repete_o_pedido_nem_as_opcoes():
    estado, = mover_painel([CERTA, CERTA], [[ABRIR, FECHAR, ABRIR]])["estados"]
    assert (estado["pedidos"], estado["escondido"], estado["grupos"]) == (1, False, GRUPOS)
