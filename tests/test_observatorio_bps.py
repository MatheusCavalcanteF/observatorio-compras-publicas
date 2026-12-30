"""Leitor do Banco de Preços em Saúde: contrato, motivos de exclusão e o que nunca pode sair. Sem rede; tudo aqui é inventado."""
import csv
import io
import socket
import traceback
import tracemalloc
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from investigacao.comum import PASTA_RESULTADOS
from observatorio import bps as b
from observatorio import licitacon
from tests.compressao import FORA_DO_CONTRATO, conferir_recusa, recomprimir
from tests.ficticio import CPF, DISTRIBUIDORA, HOSTIL, INDUSTRIA, NOMES_SECRETOS, PALAVRAS_SECRETAS

PACIENTE = f"Compra para o paciente {NOMES_SECRETOS['pf']}, CPF {CPF}"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


# ---------- fábricas ----------

PADRAO = {
    "ano_compra": "2026", "cnpj_instituicao": INDUSTRIA, "sg_uf": "PR", "ds_esfera": "MUNICIPAL", "dt_compra": "10/03/2026",
    "dt_insercao": "15/05/2026", "validade_compra": "12", "co_catmat": "268856", "ds_item": "LOSARTANA POTÁSSICA, DOSAGEM: 50 MG",
    "co_pdm": "8001", "co_classe": "6505", "no_classe": "DROGAS E MEDICAMENTOS", "fg_generico": "S", "tp_compra": "ADMINISTRATIVA",
    "cnpj_fornecedor": DISTRIBUIDORA, "no_fornecedor": NOMES_SECRETOS["mei"], "cnpj_fabricante": HOSTIL, "no_fabricante": NOMES_SECRETOS["slu"],
    "qt_medicamento": "7500", "ds_observacao": PACIENTE, "no_instituicao": "FUNDO MUNICIPAL DE SAUDE DE EXEMPLO", "no_municipio": "EXEMPLO",
    "un_medida_capacidade": "COMPRIMIDO", "no_pdm": "LOSARTANA POTÁSSICA", "nu_processo_compra": "7/2026", "un_fornecimento": "COMPRIMIDO",
    "registro_anvisa": "1234567890123", "modalidade": "Pregão", "vl_preco_unitario": "0.06", "vl_preco_total": "450.0"}
AMPOLA = {"un_fornecimento": "AMPOLA", "un_medida_capacidade": "AMPOLA 1,00 ML", "vl_capacidade": "100.0", "sg_unidade_medida": "ML"}
SEM_UNIDADE = {"un_fornecimento": "", "un_medida_capacidade": "", "vl_capacidade": "300.0", "sg_unidade_medida": "UN"}


def registro(numero=1, **campos) -> list[str]:
    assert set(campos) <= set(b.COLUNAS), "campo que o arquivo não tem"
    return [{**PADRAO, "co_seq_bps": str(numero), **campos}.get(coluna, "") for coluna in b.COLUNAS]


def _csv(linhas) -> bytes:
    saida = io.StringIO(newline="")
    csv.writer(saida, delimiter=";", lineterminator="\r\n").writerows(linhas)
    return saida.getvalue().encode("utf-8")


def zipar(pasta: Path, registros=(), ano=2026, corpo: bytes | None = None, membros: dict | None = None) -> Path:
    caminho = pasta / f"{ano}_csv.zip"
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as pacote:
        for nome, bruto in ({f"{ano}.csv": _csv([b.COLUNAS, *registros]) if corpo is None else corpo} if membros is None else membros).items():
            pacote.writestr(nome, bruto)
    return caminho


def ler(*caminhos: Path) -> tuple[list[b.PrecoEmSaude], dict]:
    contagem = Counter()
    precos = list(b.ler_precos(caminhos, contagem))
    return precos, dict(contagem)


# ---------- o que sai ----------

def test_o_preco_sai_sem_fornecedor_fabricante_comprador_nem_observacao(tmp_path):
    precos, contagem = ler(zipar(tmp_path, [registro(ds_item=" LOSARTANA  POTÁSSICA ")]))
    assert precos == [b.PrecoEmSaude(1, 268856, "LOSARTANA POTÁSSICA", "COMPRIMIDO", None, None, 7500, 0.06, "2026-03-10", "2026-05-15", "PR",
                                     "EXEMPLO", "MUNICIPAL", "Pregão", "1234567890123", 1, 1)]
    assert contagem == {b.REGISTROS: 1, b.ACEITOS: 1}
    assert not any(texto in repr(precos) for texto in (CPF, DISTRIBUIDORA, INDUSTRIA, HOSTIL, "paciente", "FUNDO", *PALAVRAS_SECRETAS))


@pytest.mark.parametrize("campos, esperado", [
    (AMPOLA, ("AMPOLA", 1.0, "ML")), ({}, ("COMPRIMIDO", None, None)),
    ({"un_fornecimento": "CÁPSULA", "un_medida_capacidade": "CÁPSULA"}, ("CAPSULA", None, None)),
    ({"un_fornecimento": "TUBETE", "un_medida_capacidade": "TUBETE 1,80 ML", "vl_capacidade": "180.0", "sg_unidade_medida": "ML"},
     ("TUBETE", 1.8, "ML")),
    ({"un_fornecimento": "FRASCO", "un_medida_capacidade": "FRASCO 1000,00 ML", "vl_capacidade": "100000.0", "sg_unidade_medida": "ML"},
     ("FRASCO", 1000.0, "ML"))])
def test_capacidade_vem_em_centesimos(tmp_path, campos, esperado):
    (preco,), _ = ler(zipar(tmp_path, [registro(**campos)]))
    assert (preco.unidade, preco.capacidade, preco.medida) == esperado


def test_compra_e_comprador_sao_contados_entre_arquivos(tmp_path):
    do_ano = zipar(tmp_path, [registro(1), registro(2), registro(3, nu_processo_compra="8/2026"), registro(4, cnpj_instituicao=HOSTIL),
                              registro(5, nu_processo_compra=""), registro(6, nu_processo_compra="")])
    anterior = zipar(tmp_path, [registro(7, ano_compra="2025", dt_compra="10/12/2025")], ano=2025)
    precos, _ = ler(do_ano, anterior)
    assert [preco.compra for preco in precos] == [1, 1, 2, 3, 4, 5, 1]
    assert [preco.comprador for preco in precos] == [1, 1, 1, 2, 1, 1, 1]


def test_cnpj_do_comprador_com_e_sem_pontuacao_e_o_mesmo(tmp_path):
    pontuado = f"{INDUSTRIA[:2]}.{INDUSTRIA[2:5]}.{INDUSTRIA[5:8]}/{INDUSTRIA[8:12]}-{INDUSTRIA[12:]}"
    precos, _ = ler(zipar(tmp_path, [registro(1), registro(2, cnpj_instituicao=pontuado)]))
    assert [(preco.compra, preco.comprador) for preco in precos] == [(1, 1), (1, 1)]


def test_campos_que_podem_vir_vazios(tmp_path):
    (preco,), _ = ler(zipar(tmp_path, [registro(dt_insercao="", registro_anvisa="", co_pdm="", no_instituicao="", ds_observacao="")]))
    assert preco.inserido_em is None and preco.registro_anvisa is None


# ---------- o que fica de fora ----------

@pytest.mark.parametrize("campos, motivo", [
    ({"ds_esfera": "PRIVADA"}, b.COMPRADOR_PRIVADO), ({"tp_compra": "JUDICIAL"}, b.POR_ORDEM_JUDICIAL),
    ({"cnpj_fornecedor": CPF}, b.FORNECEDOR_SEM_CNPJ), ({"cnpj_fornecedor": ""}, b.FORNECEDOR_SEM_CNPJ),
    ({"cnpj_fornecedor": DISTRIBUIDORA[:-1] + str((int(DISTRIBUIDORA[-1]) + 1) % 10)}, b.FORNECEDOR_SEM_CNPJ),
    ({"cnpj_fornecedor": "0" * 14}, b.FORNECEDOR_SEM_CNPJ), ({"ds_item": f"LOSARTANA {CPF}"}, b.CPF_NO_TEXTO),
    ({"ds_item": f"LOSARTANA {CPF[:3]}.{CPF[3:6]}.{CPF[6:9]}-{CPF[9:]}"}, b.CPF_NO_TEXTO), (SEM_UNIDADE, b.SEM_UNIDADE),
    ({"vl_preco_unitario": "0.0", "vl_preco_total": "0.0"}, b.SEM_PRECO), ({"qt_medicamento": "0", "vl_preco_total": "0.0"}, b.SEM_QUANTIDADE),
    ({"vl_preco_total": "460.0"}, b.NAO_FECHA)])
def test_motivo_de_ficar_de_fora(tmp_path, campos, motivo):
    precos, contagem = ler(zipar(tmp_path, [registro(**campos)]))
    assert precos == [] and contagem == {b.REGISTROS: 1, motivo: 1}


@pytest.mark.parametrize("documento", ["000.111.222 - 33", "000.111.222–33", "000. 111. 222-33", "000.111.222/33", "000111222-33", "000 111 222 33"])
def test_descricao_com_cpf_escrito_de_outro_jeito_fica_de_fora(tmp_path, documento):
    precos, contagem = ler(zipar(tmp_path, [registro(ds_item=f"LOSARTANA, PARA {documento}")]))
    assert precos == [] and contagem == {b.REGISTROS: 1, b.CPF_NO_TEXTO: 1}


@pytest.mark.parametrize("trecho", ["R$ 123.456.789,09", "220/380/440 60 HZ", "10/03/2026", "REGISTRO 1234567890123", "100 MG/ML, 10 ML"])
def test_descricao_com_outro_numero_continua(tmp_path, trecho):
    precos, contagem = ler(zipar(tmp_path, [registro(ds_item=f"LOSARTANA {trecho}")]))
    assert len(precos) == 1 and contagem == {b.REGISTROS: 1, b.ACEITOS: 1}


def test_vale_o_primeiro_motivo_e_a_conta_fecha(tmp_path):
    precos, contagem = ler(zipar(tmp_path, [
        registro(1), registro(2, tp_compra="JUDICIAL", cnpj_fornecedor=CPF), registro(3, cnpj_fornecedor=CPF, vl_preco_total="1"),
        registro(4, vl_preco_total="1")]))
    assert len(precos) == 1 and contagem == {b.REGISTROS: 4, b.ACEITOS: 1, b.POR_ORDEM_JUDICIAL: 1, b.FORNECEDOR_SEM_CNPJ: 1, b.NAO_FECHA: 1}
    assert len(set(b.MOTIVOS)) == 8


@pytest.mark.parametrize("preco, quantidade, total, fecha", [
    ("0.333", "3", "1.0", True), ("0.01", "1", "0.02", True), ("0.01", "1", "0.031", False), ("10", "10", "101", True), ("10", "10", "101.2", False)])
def test_folga_do_total(tmp_path, preco, quantidade, total, fecha):
    precos, _ = ler(zipar(tmp_path, [registro(vl_preco_unitario=preco, qt_medicamento=quantidade, vl_preco_total=total)]))
    assert len(precos) == fecha


# ---------- contrato ----------

@pytest.mark.parametrize("campos, mensagem", [
    ({"co_seq_bps": "x"}, "2026.csv, linha 2: co_seq_bps"), ({"dt_compra": "2026-03-10"}, "dt_compra"), ({"dt_compra": "30/02/2026"}, "calendário"),
    ({"dt_compra": "10/03/2025"}, "mesmo ano"), ({"ano_compra": "2025"}, "mesmo ano"),
    ({"ano_compra": "2025", "dt_compra": "10/03/2025"}, "mesmo ano"), ({"ds_esfera": "DISTRITAL"}, "ds_esfera"), ({"tp_compra": ""}, "tp_compra"),
    ({"sg_uf": "XX"}, "sg_uf"), ({"no_municipio": " "}, "no_municipio"), ({"modalidade": ""}, "modalidade"), ({"ds_item": ""}, "ds_item"),
    ({"co_catmat": "BR0268856"}, "co_catmat"), ({"co_catmat": "٢٦٨٨٥٦"}, "co_catmat"), ({"registro_anvisa": "123"}, "registro_anvisa"),
    ({"cnpj_instituicao": CPF}, "cnpj_instituicao"), ({"qt_medicamento": "10,5"}, "qt_medicamento"), ({"vl_preco_unitario": "0,06"}, "vl_preco_unitario"),
    ({"vl_preco_unitario": "nan"}, "vl_preco_unitario"), ({"vl_preco_total": ""}, "vl_preco_total"), ({"dt_insercao": "ontem"}, "dt_insercao"),
    ({**AMPOLA, "vl_capacidade": "1.0"}, "un_medida_capacidade"), ({**AMPOLA, "sg_unidade_medida": ""}, "sg_unidade_medida"),
    ({**AMPOLA, "vl_capacidade": ""}, "vl_capacidade"), ({"un_fornecimento": ""}, "un_medida_capacidade")])
def test_campo_fora_do_contrato_para_a_leitura(tmp_path, campos, mensagem):
    with pytest.raises(b.BpsInvalido, match=mensagem) as erro:
        ler(zipar(tmp_path, [registro(**campos)]))
    assert erro.value.__suppress_context__


def test_registro_repetido_para_a_leitura_mesmo_em_outro_arquivo(tmp_path):
    with pytest.raises(b.BpsInvalido, match="linha 3: registro repetido"):
        ler(zipar(tmp_path, [registro(1), registro(1)]))
    with pytest.raises(b.BpsInvalido, match="2025.csv, linha 2: registro repetido"):
        ler(zipar(tmp_path, [registro(1)]), zipar(tmp_path, [registro(1, ano_compra="2025", dt_compra="10/12/2025")], ano=2025))


def test_cabecalho_e_conferido_na_ordem(tmp_path):
    trocado = [b.COLUNAS[1], b.COLUNAS[0], *b.COLUNAS[2:]]
    for cabecalho in (trocado, b.COLUNAS[:-1], (*b.COLUNAS, "nova"), ()):
        with pytest.raises(b.BpsInvalido, match="2026.csv: o cabeçalho"):
            ler(zipar(tmp_path, corpo=_csv([cabecalho])))


def test_linha_curta_codificacao_e_aspas(tmp_path):
    with pytest.raises(b.BpsInvalido, match="2026.csv, linha 2: número de colunas"):
        ler(zipar(tmp_path, [registro()[:-1]]))
    cabecalho = _csv([b.COLUNAS])
    for corpo in (cabecalho + b"\xff\xfe", cabecalho + b'"aberta'):
        with pytest.raises(b.BpsInvalido, match="não é um CSV em UTF-8"):
            ler(zipar(tmp_path, corpo=corpo))


def test_linha_sem_quebra_acima_do_teto_para_sem_encher_a_memoria(tmp_path):
    gigante = 30_000_000
    caminho = zipar(tmp_path, corpo=_csv([b.COLUNAS]) + b"x" * gigante)
    assert caminho.stat().st_size < 100_000
    tracemalloc.start()
    try:
        with pytest.raises(b.BpsInvalido, match=f"^2026.csv, linha 2: passa de {licitacon.LIMITE_DA_LINHA} caracteres$") as erro:
            ler(caminho)
        assert tracemalloc.get_traced_memory()[1] < gigante // 3
    finally:
        tracemalloc.stop()
    assert erro.value.__suppress_context__


def test_teto_vale_para_o_cabecalho_e_conta_as_quebras_entre_aspas(tmp_path):
    quebras = b'"\n";' * (licitacon.LIMITE_DA_LINHA // 2)
    for corpo, linha in ((b"x" * (licitacon.LIMITE_DA_LINHA + 1), 1), (_csv([b.COLUNAS]) + quebras, 2)):
        with pytest.raises(b.BpsInvalido, match=f"^2026.csv, linha {linha}: passa de"):
            ler(zipar(tmp_path, corpo=corpo))


def test_teto_e_por_linha_e_nao_pelo_arquivo(tmp_path, monkeypatch):
    registros = [registro(numero, ds_observacao="PRIMEIRA\nSEGUNDA") for numero in range(1, 6)]
    caminho = zipar(tmp_path, registros)
    maior = max(len(_csv([linha]).decode("utf-8")) for linha in (b.COLUNAS, *registros))
    monkeypatch.setattr(licitacon, "LIMITE_DA_LINHA", maior)
    assert len(ler(caminho)[0]) == 5
    monkeypatch.setattr(licitacon, "LIMITE_DA_LINHA", maior - 1)
    with pytest.raises(b.BpsInvalido, match="passa de"):
        ler(caminho)


def test_zip_ruim(tmp_path, monkeypatch):
    falso = tmp_path / "x.zip"
    falso.write_bytes(b"nada")
    with pytest.raises(b.BpsInvalido, match="zip íntegro"):
        ler(falso)
    with pytest.raises(b.BpsInvalido, match="não pôde ser lido"):
        ler(tmp_path / "outro.zip")
    for membros in ({}, {"2026.csv": b"", "2025.csv": b""}, {"../2026.csv": b""}, {"dados.csv": b""}):
        with pytest.raises(b.BpsInvalido, match="um CSV só"):
            ler(zipar(tmp_path, membros=membros))
    certo = zipar(tmp_path, [registro()])
    monkeypatch.setattr(b, "LIMITE_ABERTO", 10)
    with pytest.raises(b.BpsInvalido, match="grande demais"):
        ler(certo)


@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_zip_em_outro_metodo_e_recusado_sem_abrir(tmp_path, monkeypatch, metodo, estragado):
    caminho = zipar(tmp_path, [registro()])
    caminho.write_bytes(recomprimir(caminho.read_bytes(), metodo, estragado))
    conferir_recusa(monkeypatch, lambda: ler(caminho), b.BpsInvalido, "^O arquivo do BPS não é um zip íntegro$", [CPF, *PALAVRAS_SECRETAS])


def test_o_zip_nao_pode_estar_em_pasta_versionada():
    with pytest.raises(b.BpsInvalido, match="dados/"):
        ler(PASTA_RESULTADOS / "2026_csv.zip")


@pytest.mark.parametrize("campos", [
    {"co_seq_bps": NOMES_SECRETOS["pf"]}, {"qt_medicamento": CPF + "x"}, {"cnpj_instituicao": CPF}, {"registro_anvisa": CPF},
    {"sg_uf": NOMES_SECRETOS["pf"]}, {"un_medida_capacidade": NOMES_SECRETOS["pf"]}, {"dt_insercao": NOMES_SECRETOS["pf"]}])
def test_a_mensagem_de_erro_nao_traz_o_conteudo(tmp_path, campos):
    with pytest.raises(b.BpsInvalido) as erro:
        ler(zipar(tmp_path, [registro(**campos)]))
    rastro = "".join(traceback.format_exception(erro.value))
    assert CPF not in rastro and not any(palavra in rastro for palavra in PALAVRAS_SECRETAS)
