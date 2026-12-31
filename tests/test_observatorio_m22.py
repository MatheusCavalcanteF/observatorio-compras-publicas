"""Medição 22: escolha dos códigos, descrição dos serviços, leitura do IBGE, sondas e o resultado versionado. Sem rede e com dados inventados."""
import copy
import json
import re
import socket
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from investigacao import m22_servicos_e_referencias as m22
from investigacao.coleta import Coletor, carregar_catalogo
from investigacao.comum import PASTA_RESULTADOS
from investigacao.m16_fornecedores_da_pesquisa_de_precos import MedicaoInterrompida
from observatorio import servicos as s
from observatorio.sancoes import _CPF_NO_TEXTO
from tests.ficticio import CPF, DISTRIBUIDORA, NOMES_SECRETOS, PALAVRAS_SECRETAS
from tests.test_observatorio_servicos import registro

RESULTADO = PASTA_RESULTADOS / "m22_servicos_e_referencias.json"
MES = m22.ULTIMO_MES


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def item(codigo, unidade="UNIDADE", tipo="serviço", valor=10.0, **campos) -> dict:
    return {"tipo": tipo, "codigo": codigo, "unidade": unidade, "tem_resultado": valor is not None, "preco": valor, "criterio": "Menor preço",
            "quantidade": 1.0, **campos}


def servico(codigo, ativo=True, classe=1) -> dict:
    return {"codigoServico": codigo, "nomeServico": f"SERVICO  {codigo}", "statusServico": ativo, "codigoGrupo": 1, "codigoClasse": classe}


def par(codigo, unidade) -> dict:
    return {"codigoServico": codigo, "nomeUnidadeMedida": unidade}


class MedicaoFalsa:
    """Devolve respostas prontas, por endereço e parâmetros de busca, como `Medicao` faria com o cache."""

    def __init__(self, respostas: dict):
        self.respostas = respostas

    def json(self, base, parametros=None):
        return copy.deepcopy(self.respostas[base, (parametros or {}).get("codigoItemCatalogo"), (parametros or {}).get("pagina")])

    def obter(self, base, parametros=None):
        corpo = json.dumps(self.json(base, parametros)).encode()
        return SimpleNamespace(status=200, corpo=corpo, json=lambda: json.loads(corpo), coletado_em="2026-12-25T12:00:00Z",
                               url=f"{base}?codigoItemCatalogo={parametros['codigoItemCatalogo']}&pagina=1&tamanhoPagina=500")


def pagina(resultado, total=None, paginas=1) -> dict:
    return {"resultado": resultado, "totalRegistros": len(resultado) if total is None else total, "totalPaginas": paginas}


# ---------- a escolha dos códigos ----------

def itens_de_exemplo() -> list[dict]:
    itens = [item(codigo) for codigo in range(1, 8) for _ in range(20 - codigo)]
    itens += [item(50, "METRO QUADRADO")] * 3 + [item(51, "METRO QUADRADO")] * 2 + [item(1, "HORA")] * 9 + [item(52, "OUTRAS UNIDADES")]
    itens += [item(codigo) for codigo in range(100, 130)] + [item(200, valor=None), item(201, valor=0.0)]
    return itens + [item(300, tipo="material")] * 99 + [item(None)] * 99


def test_escolha_tem_as_tres_partes_sem_repetir_e_e_sempre_a_mesma():
    partes = m22.escolher(itens_de_exemplo())
    assert partes["mais comuns"] == [1, 2, 3, 4, 5] and partes["por unidade"] == [50]  # HORA também levaria ao 1, que já entrou
    sorteados = partes["sorteados"]
    assert len(sorteados) == m22.SORTEADOS and not {1, 2, 3, 4, 5, 50, 200, 201, 300} & set(sorteados)
    assert m22.escolher(list(reversed(itens_de_exemplo()))) == partes


@pytest.mark.parametrize("vazia", ["", None])
def test_item_sem_unidade_nao_leva_codigo_para_a_parte_por_unidade(vazia):
    itens = itens_de_exemplo()
    assert m22.escolher([*itens, *[item(60, vazia, valor=None)] * 5]) == m22.escolher(itens)


def test_confirmacao_so_sorteia_o_que_ainda_nao_foi_lido():
    itens = [item(codigo) for codigo in range(1, 20)]
    catalogo = [servico(codigo, ativo=codigo != 3) for codigo in range(1, 30)]
    unidades = [par(codigo, "UNIDADE") for codigo in range(1, 30)] + [par(codigo, "METRO CÚBICO") for codigo in (2, 3, 4, 5, 6, 7, 8, 9, 25)]
    codigos, universo = m22.de_confirmacao(itens, catalogo, unidades, {4})
    # O 3 está inativo, o 4 já foi lido, e o 25 não apareceu na medição 3.
    assert universo == 6 and len(codigos) == m22.DE_CONFIRMACAO and set(codigos) <= {2, 5, 6, 7, 8, 9}
    assert m22.de_confirmacao(itens, catalogo, unidades, {4}) == (codigos, universo)


def test_unidade_nova_no_catalogo_para_a_medicao():
    with pytest.raises(m22.MedicaoParada, match="não conhece"):
        m22.unidades_por_servico([par(1, "UNIDADE"), par(1, "PALMO")])


def test_paginas_do_catalogo_precisam_somar_o_total():
    respostas = {("base", None, 1): pagina([1, 2], 3, 2), ("base", None, 2): pagina([3], 3, 2)}
    assert m22.paginas(MedicaoFalsa(respostas), "base", {}) == [1, 2, 3]
    respostas["base", None, 2]["resultado"] = []
    with pytest.raises(m22.MedicaoParada, match="não somam"):
        m22.paginas(MedicaoFalsa(respostas), "base", {})


# ---------- serviços ----------

def test_descricao_do_catalogo():
    dados = m22.descrever_catalogo([servico(1), servico(2, classe=None), servico(3, ativo=False), servico(4)],
                                   [par(1, "UNIDADE"), par(2, "UNIDADE"), par(2, "HORA"), par(3, "MÊS / MESES")])
    assert (dados["servicos"], dados["ativos"], dados["grupos"], dados["com_a_classe_informada"]) == (4, 3, 1, 3)
    assert dados["servicos_por_unidade"] == {"UNIDADE": 2, "HORA": 1, "MES / MESES": 1}
    assert (dados["servicos_que_so_aceitam_UNIDADE"], dados["com_alguma_unidade_que_mede"], dados["servicos_sem_unidade"]) == (1, 1, 1)


def lote(quantos=24, primeira=0, **campos) -> list[dict]:
    """Preços de 10 a 12, de doze compras."""
    return [registro(primeira + n, idCompra=f"012345{n % 12:011d}", precoUnitario=10.0 + n % 3, **campos) for n in range(quantos)]


def test_descricao_dos_grupos_separa_a_quantidade_1():
    registros = [*lote(), *lote(5, 100, quantidade=1.0), *lote(30, 200, nomeUnidadeMedida="UNIDADE"), *lote(20, 300, nomeUnidadeMedida=None),
                 *lote(19, 400, nomeUnidadeMedida="HORA"), *lote(40, 500, criterioJulgamento="0")]
    for contratado in registros[24:29]:
        contratado["precoUnitario"] = 50_000.0
    grupos = {grupo["unidade"]: grupo for grupo in m22.descrever_grupos([s.normalizar(linha) for linha in registros])}
    assert set(grupos) == {"METRO QUADRADO", "UNIDADE", "sem unidade"}  # HORA não chega a 20, e critério não confirmado não forma grupo
    metro = grupos["METRO QUADRADO"]
    assert (metro["todos"]["precos"], metro["com_quantidade_maior_que_1"]["precos"], metro["motivo"]) == (29, 24, None)
    assert metro["com_quantidade_1"] == {"precos": 5, "mediana": 50_000.0} and metro["todos"]["maximo_sobre_minimo_em_potencia_de_10"] == 3.7
    assert grupos["UNIDADE"]["motivo"] == s.UNIDADE_QUE_NAO_MEDE and grupos["UNIDADE"]["motivo_sem_olhar_a_unidade"] is None
    assert grupos["sem unidade"]["motivo"] == s.SEM_UNIDADE

    resumo = m22.resumir_grupos([{"codigo": 100, "grupos": list(grupos.values())}, {"codigo": 101, "grupos": [grupos["UNIDADE"]]}])
    assert resumo["por_motivo"] == {s.UNIDADE_QUE_NAO_MEDE: 2, "comparável": 1, "sem unidade": 1}
    assert resumo["codigos_com_grupo_comparavel"] == [100] and resumo["mediana_com_quantidade_1_sobre_a_dos_outros"] == [4545.5]
    assert (resumo["grupos_em_unidade_que_mede"], resumo["onde_nao_mede_passariam_sem_olhar_a_unidade"]) == (1, 3)


def test_grupo_so_com_quantidade_1():
    (grupo,) = m22.descrever_grupos([s.normalizar(linha) for linha in lote(20, quantidade=1.0)])
    assert grupo["com_quantidade_maior_que_1"] is None and grupo["motivo"] == s.POUCOS_PRECOS
    assert grupo["mediana_com_quantidade_1_sobre_a_dos_outros"] is None


@pytest.mark.parametrize("com_uma, razao", [(3, 5000.0), (2, None)])
def test_razao_entre_medianas_usa_o_valor_inteiro(com_uma, razao):
    # R$ 0,004 por minuto: em centavos daria zero, e a conta pararia.
    baratos = [registro(n, precoUnitario=0.004, nomeUnidadeMedida="MINUTOS") for n in range(20)]
    contratos = [registro(100 + n, precoUnitario=20.0, quantidade=1.0, nomeUnidadeMedida="MINUTOS") for n in range(com_uma)]
    (grupo,) = m22.descrever_grupos([s.normalizar(linha) for linha in baratos + contratos])
    assert grupo["mediana_com_quantidade_1_sobre_a_dos_outros"] == razao
    resumo = m22.resumir_grupos([{"codigo": 1, "grupos": [grupo]}])
    assert resumo["mediana_com_quantidade_1_sobre_a_dos_outros"] == ([razao] if razao else [])


def test_codigo_sem_nenhum_registro():
    dados = m22.descrever_codigo(pagina([]), 100, "sorteados", "SERVICO")
    assert (dados["registros_lidos"], dados["datas"], dados["entram_na_comparacao"], dados["grupos"]) == (0, None, 0, [])


def linhas_de_material(variacoes) -> list[dict]:
    """Um grupo por variação pedida: doze preços 1 e doze do valor dela, cada um de uma compra. O primeiro tem quantidade 1."""
    return [{"codigo": codigo, "unidade": "UN", "capacidade": 0.0, "criterio": s.PRECO_UNITARIO, "preco": 1.0 if n < 12 else razao,
             "quantidade": 1.0 if n == 0 else 2.0, "compra": str(n)} for codigo, razao in enumerate(variacoes) for n in range(24)]


def test_regua_dos_materiais_para_se_os_limites_do_modulo_forem_outros(monkeypatch):
    linhas = linhas_de_material([1.5, 2.0, 2.0, 2.0, 5.0])
    with pytest.raises(m22.MedicaoParada, match="limites"):
        m22.medir_materiais(linhas)
    monkeypatch.setattr(s, "VARIACAO_MAXIMA_ENTRE_PRECOS", 2.0)
    monkeypatch.setattr(s, "VARIACAO_MAXIMA_ENTRE_COMPRAS", 2.0)
    dados = m22.medir_materiais(linhas + [{**linhas[0], "codigo": 99}])
    assert (dados["grupos_com_20_precos_ou_mais"], dados["grupos_com_10_compras_tambem"], dados["passam_na_mesma_regra"]) == (5, 5, 4)
    assert dados["parcela_com_quantidade_1"] == round(6 / 121, 4)


def test_medicao_dos_servicos_nao_identifica_ninguem(tmp_path, monkeypatch):
    itens = [item(100, "METRO QUADRADO"), item(101)]
    respostas = {(m22.CATALOGO, None, 1): pagina([servico(100), servico(101)]),
                 (m22.UNIDADES, None, 1): pagina([par(100, "METRO QUADRADO"), par(101, "UNIDADE")]),
                 (m22.PRECO_SERVICO, 100, 1): pagina(lote(), 700, 2),
                 (m22.PRECO_SERVICO, 101, 1): pagina(lote(3, 900, codigoItemCatalogo=101, niFornecedor=DISTRIBUIDORA, criterioJulgamento="4",
                                                          nomeFornecedor="DISTRIBUIDORA MODELO LTDA"))}
    monkeypatch.setattr(m22, "medir_materiais", lambda linhas: {})
    monkeypatch.setattr(m22, "nomes_dos_criterios", lambda m: {})
    dados, registros = m22.medir_servicos(MedicaoFalsa(respostas), tmp_path, itens, [])
    lidos = dados["lidos"]
    assert (lidos["registros"], lidos["registros_na_fonte"], lidos["paginas_de_500_para_ler_tudo"]) == (27, 703, 3)
    assert lidos["fornecedores_pela_classe"]["pessoa física"] == 24
    assert lidos["parcela_de_pessoa_fisica_ou_empresario_individual"] == round(24 / 27, 4)
    assert lidos["registros_com_numero_no_formato_de_cpf_no_texto"] == {"objetoCompra": 0, "descricaoDetalhadaItem": 27, "descricaoItem": 0}
    assert lidos["por_codigo_do_criterio"] == {"1": 24, "4": 3} and dados["grupos_comparaveis"] == [[100, "METRO QUADRADO"]]
    assert [codigo["nome_no_catalogo"] for codigo in dados["codigos"]] == ["SERVICO 100", "SERVICO 101"]
    gravada = (tmp_path / "servicos.json").read_text(encoding="utf-8")
    for texto in (json.dumps(dados, ensure_ascii=False), gravada):
        assert CPF not in texto and DISTRIBUIDORA not in texto and "MODELO" not in texto
        assert not any(palavra in texto.upper() for palavra in PALAVRAS_SECRETAS)
    assert s.carregar(tmp_path / "servicos.json").consultas[0]["registros_na_fonte"] == 700
    m22.conferir_antes_de_gravar(json.dumps(dados, ensure_ascii=False), registros)


@pytest.mark.parametrize("texto, erro", [
    (f"x {CPF} x", m22.MedicaoParada), (NOMES_SECRETOS["pf"].lower(), MedicaoInterrompida), (f"n{DISTRIBUIDORA}", MedicaoInterrompida)])
def test_trava_antes_de_gravar(texto, erro):
    # A mesma chave nos dois: material e serviço vêm de consultas diferentes, e nenhum pode sumir da varredura.
    registros = [registro(1), registro(1, niFornecedor=DISTRIBUIDORA, nomeFornecedor="DISTRIBUIDORA MODELO LTDA"), registro(1, niFornecedor="")]
    m22.conferir_antes_de_gravar("nada demais", registros)
    with pytest.raises(erro) as parada:
        m22.conferir_antes_de_gravar(texto, registros)
    assert texto not in str(parada.value)


# ---------- IBGE ----------

def serie_do_ibge(valores: dict, local="Brasil", nivel="N1", categorias=()) -> dict:
    return {"classificacoes": [{"id": "1", "nome": "x", "categoria": {str(n): nome}} for n, nome in enumerate(categorias)],
            "series": [{"localidade": {"id": "1", "nivel": {"id": nivel, "nome": "x"}, "nome": local}, "serie": valores}]}


def variavel(numero, unidade, *resultados) -> dict:
    return {"id": numero, "variavel": "x", "unidade": unidade, "resultados": list(resultados)}


def test_leitura_do_ibge():
    corpo = [variavel("48", "Reais", serie_do_ibge({"202610": "...", "202611": "2010.15"}, categorias=("Casa", "Alto")))]
    assert m22.ler_agregado(corpo, {"48": "Reais"}) == {"48": [("N1:Brasil", ("Casa", "Alto"), {"202610": None, "202611": 2010.15})]}
    for marca in m22.SEM_VALOR:
        assert m22.ler_agregado([variavel("48", "Reais", serie_do_ibge({"202611": marca}))], {"48": "Reais"})["48"][0][2] == {"202611": None}


@pytest.mark.parametrize("corpo", [
    None, {}, [], [variavel("48", "Mil Reais", serie_do_ibge({"202611": "1"}))], [variavel("49", "Reais", serie_do_ibge({"202611": "1"}))],
    [variavel("48", "Reais", serie_do_ibge({"202611": "1"}))] * 2, [variavel("48", "Reais", serie_do_ibge({"202613": "1"}))],
    [variavel("48", "Reais", serie_do_ibge({"2026": "1"}))], [variavel("48", "Reais", serie_do_ibge({"202611": 1.0}))],
    [variavel("48", "Reais", serie_do_ibge({"202611": "1,5"}))], [variavel("48", "Reais", serie_do_ibge({"202611": "-1"}))],
    [variavel("48", "Reais", serie_do_ibge({"202611": "nan"}))], [variavel("48", "Reais", serie_do_ibge(None))],
    [{"id": "48", "unidade": "Reais"}], [variavel("48", "Reais", {"series": []})]])
def test_resposta_do_ibge_fora_do_formato_para_a_medicao(corpo):
    with pytest.raises(m22.MedicaoParada, match="IBGE"):
        m22.ler_agregado(corpo, {"48": "Reais"})


def respostas_do_ibge() -> dict:
    meses = [f"{ano}11" for ano in range(2019, 2027)]
    def nacional(numero, valor):
        return variavel(numero, "", serie_do_ibge({"201911": "...", **{mes: str(valor * (1 + n)) for n, mes in enumerate(meses)}}))
    def local(numero, *valores):
        return variavel(numero, "Reais", *(serie_do_ibge({MES: valor}, nome, nivel) for (nome, nivel), valor in zip(
            (("Brasil", "N1"), ("Norte", "N2"), ("Acre", "N3"), ("Bahia", "N3")), valores)))
    metadados = {"periodicidade": {"frequencia": "mensal", "inicio": 201911, "fim": 202611}, "nivelTerritorial": {"Administrativo": ["N1"]},
                 "variaveis": [{"unidade": "Reais"}, {"unidade": "%"}], "classificacoes": [{"nome": "Tipo", "categorias": [1, 2]}]}
    return {"assuntos": [{"id": "XX", "agregados": []}, {"id": "SI", "agregados": [{"id": 2296, "nome": "Custo"}]}],
            "metadados": dict.fromkeys(m22.TABELAS, metadados),
            "nacional": [nacional(m22.CUSTO, 3), nacional(m22.INDICE_DO_MATERIAL, 1), nacional(m22.MATERIAL, 2), nacional(m22.MAO_DE_OBRA, 1)],
            "por_local": [local(m22.CUSTO, "24", "9", "30", "20"), local(m22.MATERIAL, "16"), local(m22.MAO_DE_OBRA, "8")],
            "projetos": [variavel("51", "Reais", serie_do_ibge({MES: "100.5"}), serie_do_ibge({MES: "-"}))],
            "precos_por_material": [variavel("52", "Reais", serie_do_ibge({"201309": "45.00"}, "Acre", "N3", ("Areia - m³",)))]}


def compra_de_cimento(data, **campos) -> dict:
    return {"classe": 5610, "codigo": 1, "nome_do_pdm": "CIMENTO", "unidade": "SC 50 KG", "capacidade": 50.0, "data": data, "criterio": s.PRECO_UNITARIO, "preco": 30.0,
            **campos}


def test_descricao_do_ibge():
    ipca = {f"{ano}-11": 1.0 for ano in range(2019, 2027)}
    compras = [compra_de_cimento("2026-11-03"), compra_de_cimento("2022-11-03"), compra_de_cimento("2018-11-03"), compra_de_cimento(None),
               compra_de_cimento("2022-11-03", preco=0.0), compra_de_cimento("2022-11-03", classe=8915)]
    dados = m22.descrever_ibge(respostas_do_ibge(), compras, ipca)
    assert dados["tabelas_do_sinapi"] == {"2296": "Custo"} and dados["metadados"]["2062"]["categorias"] == {"Tipo": 2}
    assert dados["serie_nacional"]["ultimo_valor"] == {"custo": 24.0, "material": 16.0, "mao_de_obra": 8.0}
    assert dados["serie_nacional"]["maior_diferenca_entre_o_custo_e_a_soma_das_partes"] == 0
    assert dados["por_uf_no_ultimo_mes"] == {"ufs": 2, "menor": ("N3:Bahia", 20.0), "maior": ("N3:Acre", 30.0)}
    assert dados["projetos_em_sao_paulo"]["com_valor"] == 1 and dados["precos_por_material"]["valores"] == 1
    assert dados["compras_de_material_de_construcao_no_cache"]["registros"] == 5
    correcao = dados["correcao_pelo_material_sobre_a_correcao_pelo_ipca"]
    assert (correcao["n"], correcao["minimo"], correcao["maximo"], correcao["com_mais_de_5_por_cento_de_diferenca"]) == (2, 1.0, 2.0, 1)
    assert dados["alta_acumulada_em_por_cento_ate_o_ultimo_mes"]["1 ano"] == {"material_do_sinapi": 14.3, "ipca": 0.0}


def test_as_duas_consultas_ao_ibge_precisam_concordar():
    respostas = respostas_do_ibge()
    respostas["por_local"][0]["resultados"][0]["series"][0]["serie"][MES] = "25"
    with pytest.raises(m22.MedicaoParada, match="não é o mesmo"):
        m22.descrever_ibge(respostas, [], {f"{ano}-11": 1.0 for ano in range(2019, 2027)})


# ---------- sondas ----------

def fontes(pasta: Path, chamadas: list) -> Coletor:
    """Caixa e FIPE como elas respondem: 302 para o próprio endereço com cookie, 302 para HTTP, 200 e 404."""
    def transporte(url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        assert metodo == "GET" and corpo is None and "Cookie" not in cabecalhos
        chamadas.append(url)
        if url.startswith(m22.CAIXA):
            return 302, {"location": url, "Set-Cookie": "sessao=valor-secreto"}, b""
        if url.startswith("https://www.fipe.org.br/"):
            return 302, {"Location": "http://veiculos.fipe.org.br/"}, b""
        return (404, {}, b"") if "/api/" in url else (200, {"Content-Type": "text/html"}, b"<html></html>")
    return Coletor(carregar_catalogo(), pasta / "cache", transporte, lambda _: None, lambda: 0.0)


def test_sondas_registram_a_recusa_sem_contornar_nem_repetir(tmp_path):
    chamadas, pasta = [], tmp_path / "servicos"
    sondas = m22.sondar(pasta, fontes(tmp_path, chamadas))
    assert sorted(chamadas) == sorted(m22.SONDAS.values()) and all(url.startswith("https://") for url in chamadas)
    caixa = sondas["página do SINAPI"]
    assert (caixa["status"], caixa["para_o_proprio_endereco"], caixa["manda_cookie"], caixa["recusado_pelo_cliente"]) == (302, True, True, None)
    fipe = sondas["página de veículos no site da FIPE"]
    assert fipe["redireciona_para"] == "http://veiculos.fipe.org.br/" and fipe["recusado_pelo_cliente"].startswith("Só HTTPS é aceito")
    assert sondas["consulta da FIPE por GET"]["status"] == 404 and sondas["consulta de veículos da FIPE"]["redireciona_para"] is None
    assert "valor-secreto" not in (pasta / "sondas.json").read_text(encoding="utf-8")
    assert m22.sondar(pasta, fontes(tmp_path, chamadas)) == sondas and len(chamadas) == len(m22.SONDAS)


@pytest.mark.parametrize("etapa", ["write_text", "replace"])
def test_falha_ao_gravar_as_sondas_preserva_o_arquivo_e_nao_deixa_sobra(tmp_path, monkeypatch, etapa):
    pasta, original = tmp_path / "servicos", getattr(Path, etapa)
    destino = pasta / "sondas.json"
    sondas = m22.sondar(pasta, fontes(tmp_path, []))
    sondas.pop("consulta da FIPE por GET")
    destino.write_text(json.dumps(sondas), encoding="utf-8")
    antes = destino.read_bytes()

    def falhar(caminho, *resto, **opcoes):
        if caminho.parent != pasta:  # o registro de chamadas do coletor também é gravado, e essa gravação vale
            return original(caminho, *resto, **opcoes)
        if etapa == "write_text":
            original(caminho, "metade", encoding="utf-8")
        raise PermissionError("arquivo em uso")
    monkeypatch.setattr(Path, etapa, falhar)
    with pytest.raises(PermissionError, match="em uso"):
        m22.sondar(pasta, fontes(tmp_path, []))
    assert destino.read_bytes() == antes and [item.name for item in pasta.iterdir()] == ["sondas.json"]


def test_sondas_nao_vao_para_pasta_versionada():
    with pytest.raises(m22.MedicaoParada, match="dados/"):
        m22.sondar(PASTA_RESULTADOS, fontes(Path("."), []))


def test_catalogo_de_fontes_cobre_as_sondas():
    fontes_do_catalogo = carregar_catalogo()["fontes"]
    assert {url.split("/")[2] for url in (*m22.SONDAS.values(), *m22.SERIES.values(), m22.IBGE)} <= set(fontes_do_catalogo)
    assert fontes_do_catalogo["veiculos.fipe.org.br"]["teto"] == 5


PAGINA = """<html><!-- <p><strong>NÃO disponibilizamos serviço de API.</strong></p> --><p>Os interessados em contratar a <b>Tabela Fipe
 completa</b> devem enviar e-mail</p><footer>Todos os direitos reservados</footer>
<script src="https://www.google.com/recaptcha/api.js"></script></html>"""
SCRIPT = """$.ajax({ type: 'GET' });
function crossDomainAjax(url) {
    // type: 'PUT',
    $.ajax({ url: url, type: 'POST' });
}"""


def test_o_que_a_fipe_diz_na_pagina():
    dados = m22.descrever_fipe(PAGINA, SCRIPT)
    assert dados == {"a_pagina_oferece_a_tabela_completa_por_contrato": True, "todos_os_direitos_reservados": True, "menciona_licenca_aberta": False,
                     "aviso_de_que_nao_ha_api_nem_download": "no HTML, em comentário", "carrega_recaptcha": True, "metodo_da_consulta": ["POST"]}
    visivel = m22.descrever_fipe(PAGINA.replace("<!--", "").replace("-->", ""), "")
    assert visivel["aviso_de_que_nao_ha_api_nem_download"] == "visível" and visivel["metodo_da_consulta"] == []
    sem_tag = m22.descrever_fipe("<!-- NÃO disponibilizamos serviço de API --><p>Tabela</p>", "")
    assert sem_tag["aviso_de_que_nao_ha_api_nem_download"] == "no HTML, em comentário"
    dos_dois_jeitos = m22.descrever_fipe(PAGINA + "<p>NÃO disponibilizamos serviço de API.</p>", "")
    assert dos_dois_jeitos["aviso_de_que_nao_ha_api_nem_download"] == "visível"
    vazia = m22.descrever_fipe("<p>Conteúdo sob licença aberta</p>", "")
    assert vazia["menciona_licenca_aberta"] and vazia["aviso_de_que_nao_ha_api_nem_download"] == "não achado"
    assert not vazia["a_pagina_oferece_a_tabela_completa_por_contrato"] and not vazia["carrega_recaptcha"]


# ---------- passos ----------

def test_medir_sem_as_sondas_para_antes_de_ler_o_cache(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(m22, "itens_da_medicao_3", lambda: pytest.fail("leu o cache"))
    monkeypatch.setattr(m22, "gravar", lambda *_: pytest.fail("gravou"))
    assert m22.main(["medir", "--pasta", str(tmp_path)]) == 1 and "rode o passo baixar" in capsys.readouterr().err


def linha_do_registro(url, dominio, status=200, quando="2026-12-25T12:00:00Z") -> str:
    return json.dumps({"url": url, "dominio": dominio, "status": status, "quando": quando})


def test_pedidos_contam_os_enderecos_da_medicao_mesmo_retomada_noutro_dia(tmp_path):
    primeira, depois = f"{m22.CATALOGO}?pagina=1&tamanhoPagina=500", "2026-12-29T09:00:00Z"
    sonda = m22.SONDAS["página do SINAPI"]
    linhas = [linha_do_registro(sonda, "caixa", 302, "2026-11-13T04:00:00Z"), linha_do_registro(primeira, "compras"),
              linha_do_registro("https://exemplo.gov.br/preco", "compras"), linha_do_registro("https://exemplo.gov.br/de-outra-medicao", "compras"),
              *(linha_do_registro(url, "ibge") for url in m22.SERIES.values()), *[linha_do_registro(m22.DOCUMENTACAO_DO_IBGE, "ibge", 403)] * 3,
              *(linha_do_registro(url, "sondas", 302, depois) for url in m22.SONDAS.values()),
              linha_do_registro("https://exemplo.gov.br/de-outra-medicao", "compras", quando="2027-03-01T09:00:00Z")]
    registro_de_chamadas = tmp_path / "_registro.jsonl"
    registro_de_chamadas.write_text("\n".join(linhas), encoding="utf-8")
    coletor = SimpleNamespace(pasta=tmp_path, orcamento=lambda: {dominio: {"requisicoes": 9} for dominio in ("caixa", "compras", "ibge", "sondas")})
    usados = {primeira, "https://exemplo.gov.br/preco", *m22.SERIES.values()}
    dados = m22.pedidos_desta_medicao(coletor, usados)
    assert dados["por_dominio_e_status"] == {"compras": {"200": 2}, "ibge": {"200": 4, "403": 3}, "sondas": {"302": len(m22.SONDAS)}}
    assert (dados["de"], dados["ate"]) == ("2026-12-25T12:00:00Z", depois)
    assert (dados["de_exploracao"], dados["recusas_da_documentacao_do_ibge"]) == (3, 3)
    assert dados["total_da_investigacao_por_dominio"] == {"compras": 9, "ibge": 9, "sondas": 9}
    # Falta a primeira página, uma série ou uma sonda: nenhuma conta parcial sai.
    for falta in (1, 4, len(linhas) - 2):
        registro_de_chamadas.write_text("\n".join(linhas[:falta] + linhas[falta + 1:]), encoding="utf-8")
        with pytest.raises(m22.MedicaoParada, match="rode o passo baixar"):
            m22.pedidos_desta_medicao(coletor, usados)


# ---------- o resultado versionado ----------

@pytest.fixture(scope="module")
def medido() -> dict:
    return json.loads(RESULTADO.read_text(encoding="utf-8"))


def test_o_modulo_e_o_que_a_medicao_achou(medido):
    servicos = medido["servicos"]
    assert set(servicos["catalogo"]["servicos_por_unidade"]) == set(s.UNIDADES)
    assert servicos["regra"] == {"minimo_de_precos": s.MINIMO_PARA_REGRA, "minimo_de_compras": s.MINIMO_DE_COMPRAS,
                                 "variacao_maxima_entre_precos": s.VARIACAO_MAXIMA_ENTRE_PRECOS,
                                 "variacao_maxima_entre_compras": s.VARIACAO_MAXIMA_ENTRE_COMPRAS}
    regua = servicos["regua_dos_materiais"]
    assert (regua["entre_precos"]["q3"], regua["entre_compras"]["q3"]) == (s.VARIACAO_MAXIMA_ENTRE_PRECOS, s.VARIACAO_MAXIMA_ENTRE_COMPRAS)
    assert "4: Técnica e preço" in servicos["nomes_dos_criterios_no_modulo_de_contratacoes"] and s.CRITERIOS_SO_DE_SERVICO == {"4": "técnica e preço"}
    assert set(servicos["lidos"]["por_criterio"]) <= set(s.CRITERIOS)


def test_as_contas_do_resultado_fecham(medido):
    servicos, lidos = medido["servicos"], medido["servicos"]["lidos"]
    codigos = servicos["codigos"]
    assert Counter(codigo["parte"] for codigo in codigos)["confirmação"] == m22.DE_CONFIRMACAO and len({codigo["codigo"] for codigo in codigos}) == 25
    assert lidos["registros"] == sum(codigo["registros_lidos"] for codigo in codigos) == sum(lidos["fora_da_comparacao"].values()) \
        == sum(lidos["fornecedores_pela_classe"].values()) == sum(lidos["por_ano"].values())
    assert lidos["fora_da_comparacao"]["entra"] == sum(codigo["entram_na_comparacao"] for codigo in codigos)
    assert lidos["registros_na_fonte"] == sum(codigo["registros_na_fonte"] for codigo in codigos)
    comparaveis = [[codigo["codigo"], grupo["unidade"]] for codigo in codigos for grupo in codigo["grupos"] if grupo["motivo"] is None]
    assert sorted(comparaveis) == servicos["grupos_comparaveis"] and all(s.UNIDADES[unidade] for _, unidade in comparaveis)


def test_o_orcamento_de_pedidos_foi_respeitado(medido):
    pedidos = medido["pedidos_de_rede"]["por_dominio_e_status"]
    assert sum(pedidos["dadosabertos.compras.gov.br"].values()) <= 40 and not any("receita" in dominio for dominio in pedidos)
    fontes_do_catalogo = carregar_catalogo()["fontes"]
    for dominio, total in medido["pedidos_de_rede"]["total_da_investigacao_por_dominio"].items():
        assert total <= fontes_do_catalogo[dominio]["teto"]


def test_o_resultado_nao_identifica_ninguem():
    texto = RESULTADO.read_text(encoding="utf-8")
    assert not _CPF_NO_TEXTO.search(texto) and not re.search(r"[0-9]{14}|[0-9]{2}\.[0-9]{3}\.[0-9]{3}", texto)
    assert not re.search(r"\b(?:LTDA|S/A|S\.A|EIRELI|EPP|MEI)\b", texto) and b"\r" not in RESULTADO.read_bytes()
