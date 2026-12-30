"""Leitor dos preços homologados do LicitaCon: contrato, motivos de exclusão e o que nunca pode sair. Sem rede; tudo aqui é inventado."""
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
from observatorio import licitacon as l
from tests.compressao import FORA_DO_CONTRATO, conferir_recusa, recomprimir
from tests.ficticio import CPF, DISTRIBUIDORA, NOMES_SECRETOS, PALAVRAS_SECRETAS

LINK = "https://portal.tce.rs.gov.br/aplicprod/f?p=50500:4:::NO::P4_ID_LICITACAO,P4_PAG_RETORNO,F50500_CD_ORGAO:1,2,3&cs=1aB_c-D"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


# ---------- fábricas ----------

def _linha(tabela: str, padrao: dict, campos: dict) -> list[str]:
    """Uma linha na ordem do arquivo. `vencedor` e `fornecedor` são o tipo e o número dos documentos, onde a coluna se repete."""
    documentos = {nome: campos.pop(nome, ("", "")) for nome in ("vencedor", "fornecedor")}
    valores = {**padrao, **campos}
    assert set(valores) <= set(l.COLUNAS[tabela]), "campo que a tabela não tem"
    linha = [valores.get(coluna, "") for coluna in l.COLUNAS[tabela]]
    for (tipo, numero), posicao in zip(documentos.values(), l._TIPO_DO_DOCUMENTO[tabela]):
        linha[posicao:posicao + 2] = [tipo, numero]
    return linha


def licitacao(**campos) -> list[str]:
    padrao = {"CD_ORGAO": "100", "NM_ORGAO": "PM DE EXEMPLO", "NR_LICITACAO": "7", "ANO_LICITACAO": "2026", "CD_TIPO_MODALIDADE": "PCE",
              "TP_OBJETO": "COM", "TP_NIVEL_JULGAMENTO": "I", "DT_HOMOLOGACAO": "2026-03-10", "LINK_LICITACON_CIDADAO": LINK, "DS_OBSERVACAO": NOMES_SECRETOS["pe"]}
    return [{**padrao, **campos}.get(coluna, "") for coluna in l.COLUNAS[l.LICITACAO]]


def lote(**campos) -> list[str]:
    return _linha(l.LOTE, {"CD_ORGAO": "100", "NR_LICITACAO": "7", "ANO_LICITACAO": "2026", "CD_TIPO_MODALIDADE": "PCE", "NR_LOTE": "1"}, campos)


def item(numero=1, **campos) -> list[str]:
    padrao = {"CD_ORGAO": "100", "NR_LICITACAO": "7", "ANO_LICITACAO": "2026", "CD_TIPO_MODALIDADE": "PCE", "NR_LOTE": "1", "NR_ITEM": str(numero),
              "DS_ITEM": "ARROZ BRANCO TIPO 1", "QT_ITENS": "10.0", "SG_UNIDADE_MEDIDA": "KG", "VL_UNITARIO_ESTIMADO": "9.0",
              "TP_RESULTADO_ITEM": "A", "VL_UNITARIO_HOMOLOGADO": "5.25", "VL_TOTAL_HOMOLOGADO": "52.5"}
    return _linha(l.ITEM, padrao, {"vencedor": ("J", DISTRIBUIDORA), **campos})


def _csv(linhas) -> bytes:
    saida = io.StringIO(newline="")
    csv.writer(saida, lineterminator="\r\n").writerows(linhas)
    return b"\xef\xbb\xbf" + saida.getvalue().encode("utf-8")


def zipar(pasta: Path, itens=(), licitacoes=None, lotes=None, **trocas) -> Path:
    """O zip como o tribunal publica, com a tabela de pessoas que o leitor não abre. `trocas` põe outros bytes numa tabela."""
    linhas = {l.LICITACAO: [licitacao()] if licitacoes is None else licitacoes, l.LOTE: [lote()] if lotes is None else lotes, l.ITEM: itens}
    membros = {tabela: _csv([l.COLUNAS[tabela], *conteudo]) for tabela, conteudo in linhas.items()}
    membros |= {"pessoas.csv": f"{CPF},{NOMES_SECRETOS['pf']}".encode(), **{f"{nome}.csv": corpo for nome, corpo in trocas.items()}}
    caminho = pasta / "2026.csv.zip"
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as pacote:
        for nome, corpo in membros.items():
            if corpo is not None:
                pacote.writestr(nome, corpo)
    return caminho


def ler(caminho: Path) -> tuple[list[l.PrecoHomologado], dict]:
    contagem = Counter()
    precos = list(l.ler_precos(caminho, contagem))
    return precos, dict(contagem)


# ---------- o que sai ----------

def test_o_preco_sai_com_a_chave_e_o_link_e_sem_o_fornecedor(tmp_path):
    precos, contagem = ler(zipar(tmp_path, [item(DS_ITEM=" ARROZ  BRANCO\nTIPO 1 ")]))
    assert precos == [l.PrecoHomologado(l.Chave(100, "7", 2026, "PCE"), 1, 1, "ARROZ BRANCO TIPO 1", "KG", 10.0, 5.25, "2026-03-10", LINK)]
    assert contagem == {l.ITENS: 1, l.ACEITOS: 1}
    assert DISTRIBUIDORA not in repr(precos) and not any(palavra in repr(precos) for palavra in PALAVRAS_SECRETAS)


def test_numero_com_ponto_e_licitacao_sem_data(tmp_path):
    caminho = zipar(tmp_path, [item(NR_LICITACAO="7.1")], [licitacao(NR_LICITACAO="7.1", DT_HOMOLOGACAO="")])
    (preco,), _ = ler(caminho)
    assert preco.licitacao.numero == "7.1" and preco.data is None


def test_o_mesmo_numero_em_outro_orgao_ou_modalidade_e_outra_licitacao(tmp_path):
    outras = [{"CD_ORGAO": "101"}, {"CD_TIPO_MODALIDADE": "PCP"}, {"ANO_LICITACAO": "2025"}]
    precos, _ = ler(zipar(tmp_path, [item(), *(item(**outra) for outra in outras)], [licitacao(), *(licitacao(**outra) for outra in outras)]))
    assert len({preco.licitacao for preco in precos}) == 4


# ---------- o que fica de fora ----------

@pytest.mark.parametrize("campos, da_licitacao, motivo", [
    ({}, {"TP_OBJETO": "CSE"}, l.OUTRO_OBJETO), ({}, {"TP_OBJETO": "OSE"}, l.OUTRO_OBJETO),
    ({"VL_UNITARIO_HOMOLOGADO": ""}, {}, l.SEM_PRECO), ({"VL_UNITARIO_HOMOLOGADO": "0.0"}, {}, l.SEM_PRECO),
    ({"VL_UNITARIO_HOMOLOGADO": "-1.0"}, {}, l.SEM_PRECO), ({"SG_UNIDADE_MEDIDA": "%"}, {}, l.EM_PORCENTAGEM),
    ({"QT_ITENS": "0.0", "VL_TOTAL_HOMOLOGADO": "0.0"}, {}, l.SEM_QUANTIDADE),
    ({"QT_ITENS": "-10.0", "VL_TOTAL_HOMOLOGADO": "-52.5"}, {}, l.SEM_QUANTIDADE), ({"vencedor": ("", "")}, {}, l.VENCEDOR_SEM_CNPJ),
    ({"vencedor": ("F", CPF)}, {}, l.VENCEDOR_SEM_CNPJ), ({"fornecedor": ("F", CPF)}, {}, l.VENCEDOR_SEM_CNPJ),
    ({"vencedor": ("E", "X1")}, {}, l.VENCEDOR_SEM_CNPJ), ({"vencedor": ("P", "1")}, {}, l.VENCEDOR_SEM_CNPJ),
    ({"vencedor": ("Z", "1")}, {}, l.VENCEDOR_SEM_CNPJ),
    ({}, {"TP_DOCUMENTO_VENCEDOR": "F", "NR_DOCUMENTO_VENCEDOR": CPF}, l.VENCEDOR_SEM_CNPJ),
    ({}, {"TP_DOCUMENTO_FORNECEDOR": "F", "NR_DOCUMENTO_FORNECEDOR": CPF}, l.VENCEDOR_SEM_CNPJ),
    ({"DS_ITEM": f"Entrega a {CPF}"}, {}, l.CPF_NO_TEXTO), ({"VL_TOTAL_HOMOLOGADO": "53.1"}, {}, l.NAO_FECHA),
    ({"QT_ITENS": "1.0"}, {}, l.NAO_FECHA)])
def test_motivo_de_ficar_de_fora(tmp_path, campos, da_licitacao, motivo):
    precos, contagem = ler(zipar(tmp_path, [item(**campos)], [licitacao(**da_licitacao)]))
    assert precos == [] and contagem == {l.ITENS: 1, motivo: 1}


@pytest.mark.parametrize("numero", ["111222333-44", "111 222 333 44", "111.222.333/44", "111.222.333 - 44", "111.222.333–44", "111.222.333.44",
                                    "111.222.333" + "-44", "11122233344"])
def test_cpf_com_qualquer_separador_na_descricao_tira_o_item(tmp_path, numero):
    precos, contagem = ler(zipar(tmp_path, [item(DS_ITEM=f"Entrega a {numero}, em casa")]))
    assert precos == [] and contagem == {l.ITENS: 1, l.CPF_NO_TEXTO: 1}


@pytest.mark.parametrize("texto", ["LOTE DE R$ 123.456.789,09", "MOTOR 220/380/440 60 HZ", "PNEU 175/70 R13", "CNPJ 33.444.555/0001-81"])
def test_numero_que_nao_e_cpf_na_descricao_nao_tira_o_item(tmp_path, texto):
    (preco,), _ = ler(zipar(tmp_path, [item(DS_ITEM=texto)]))
    assert preco.descricao == texto


@pytest.mark.parametrize("modalidade", sorted(l.SEM_HOMOLOGACAO))
def test_modalidade_sem_valor_homologado(tmp_path, modalidade):
    _, contagem = ler(zipar(tmp_path, [item(CD_TIPO_MODALIDADE=modalidade)], [licitacao(CD_TIPO_MODALIDADE=modalidade)]))
    assert contagem == {l.ITENS: 1, l.CONTRATACAO_DIRETA: 1}


@pytest.mark.parametrize("nivel, do_item, do_lote, global_, entra", [
    ("I", "A", "", "", True), ("I", "A", "F", "", True), ("I", "", "A", "A", False), ("I", "N", "A", "A", False), ("I", "R", "", "", False),
    ("L", "", "A", "", True), ("L", "A", "F", "A", False), ("L", "A", "", "", False), ("G", "", "", "A", True), ("G", "A", "A", "R", False),
    ("", "A", "A", "A", False), ("X", "A", "A", "A", False)])
def test_so_vale_o_adjudicado_no_nivel_do_julgamento(tmp_path, nivel, do_item, do_lote, global_, entra):
    caminho = zipar(tmp_path, [item(TP_RESULTADO_ITEM=do_item)], [licitacao(TP_NIVEL_JULGAMENTO=nivel, TP_RESULTADO_GLOBAL=global_)],
                    [lote(TP_RESULTADO_LOTE=do_lote)])
    assert ler(caminho)[1] == {l.ITENS: 1, l.ACEITOS if entra else l.NAO_ADJUDICADO: 1}


@pytest.mark.parametrize("onde", ["lote", "licitação", "nenhum"])
def test_o_cnpj_do_vencedor_pode_estar_em_qualquer_nivel_mas_precisa_estar(tmp_path, onde):
    da_licitacao = {"TP_DOCUMENTO_VENCEDOR": "J"} if onde == "licitação" else {}
    do_lote = {"vencedor": ("J", DISTRIBUIDORA)} if onde == "lote" else {}
    _, contagem = ler(zipar(tmp_path, [item(vencedor=("", ""))], [licitacao(**da_licitacao)], [lote(**do_lote)]))
    assert contagem == {l.ITENS: 1, l.VENCEDOR_SEM_CNPJ if onde == "nenhum" else l.ACEITOS: 1}


def test_item_sem_linha_no_lote_vale_pelo_proprio_documento(tmp_path):
    assert ler(zipar(tmp_path, [item()], lotes=[]))[1] == {l.ITENS: 1, l.ACEITOS: 1}


@pytest.mark.parametrize("campo", ["vencedor", "fornecedor"])
def test_vencedor_do_lote_que_nao_e_cnpj_tira_os_itens_dele(tmp_path, campo):
    itens = [item(1, vencedor=("", "")), item(2, vencedor=("", ""), NR_LOTE="2")]
    precos, contagem = ler(zipar(tmp_path, itens, lotes=[lote(**{campo: ("F", CPF)}), lote(NR_LOTE="2", vencedor=("J", DISTRIBUIDORA))]))
    assert [preco.lote for preco in precos] == [2] and contagem[l.VENCEDOR_SEM_CNPJ] == 1


def test_vale_o_primeiro_motivo_e_a_conta_fecha(tmp_path):
    itens = [item(1), item(2, VL_UNITARIO_HOMOLOGADO="", vencedor=("F", CPF)), item(3, vencedor=("F", CPF), DS_ITEM=CPF),
             item(4, VL_TOTAL_HOMOLOGADO="1")]
    precos, contagem = ler(zipar(tmp_path, itens))
    assert contagem == {l.ITENS: 4, l.ACEITOS: 1, l.SEM_PRECO: 1, l.VENCEDOR_SEM_CNPJ: 1, l.NAO_FECHA: 1} and len(precos) == 1
    assert len(set(l.MOTIVOS)) == 9


@pytest.mark.parametrize("preco, quantidade, total, fecha", [
    ("0.333", "3", "1.0", True), ("0.01", "1", "0.02", True), ("0.01", "1", "0.031", False), ("10", "10", "101", True), ("10", "10", "101.2", False),
    (".5", "2", "1", True)])
def test_folga_do_total(tmp_path, preco, quantidade, total, fecha):
    precos, _ = ler(zipar(tmp_path, [item(VL_UNITARIO_HOMOLOGADO=preco, QT_ITENS=quantidade, VL_TOTAL_HOMOLOGADO=total)]))
    assert len(precos) == fecha


@pytest.mark.parametrize("campo", ["VL_UNITARIO_HOMOLOGADO", "QT_ITENS", "VL_TOTAL_HOMOLOGADO"])
def test_numero_que_vira_infinito_para_a_leitura(tmp_path, campo):
    with pytest.raises(l.LicitaconInvalido, match=f"^item.csv, linha 2: {campo} é grande demais$"):
        ler(zipar(tmp_path, [item(**{campo: "9" * 400})]))


def test_conta_que_nao_e_finita_nao_fecha(tmp_path):
    infinito = float("inf")
    assert l._fecha(5.25, 10.0, 52.5)
    assert not any(l._fecha(*valores) for valores in ((5.25, 10.0, infinito), (infinito, 1.0, infinito), (1e200, 1e200, 1e300), (1.0, 1.0, float("nan"))))
    _, contagem = ler(zipar(tmp_path, [item(VL_UNITARIO_HOMOLOGADO="9" * 200, QT_ITENS="9" * 200, VL_TOTAL_HOMOLOGADO="9" * 300)]))
    assert contagem == {l.ITENS: 1, l.NAO_FECHA: 1}


# ---------- contrato ----------

@pytest.mark.parametrize("campos, da_licitacao, mensagem", [
    ({"NR_ITEM": "x"}, {}, "item.csv, linha 2: NR_ITEM"), ({"NR_LOTE": ""}, {}, "NR_LOTE"), ({"QT_ITENS": "10,0"}, {}, "QT_ITENS"),
    ({"VL_UNITARIO_HOMOLOGADO": "5,25"}, {}, "VL_UNITARIO_HOMOLOGADO"), ({"VL_UNITARIO_HOMOLOGADO": "nan"}, {}, "VL_UNITARIO_HOMOLOGADO"),
    ({"VL_TOTAL_HOMOLOGADO": ""}, {}, "VL_TOTAL_HOMOLOGADO"), ({"SG_UNIDADE_MEDIDA": "quilo"}, {}, "SG_UNIDADE_MEDIDA"),
    ({"SG_UNIDADE_MEDIDA": ""}, {}, "SG_UNIDADE_MEDIDA"), ({"CD_ORGAO": "999"}, {}, "não está em licitacao.csv"),
    ({}, {"DT_HOMOLOGACAO": "10/03/2026"}, "licitacao.csv, linha 2: DT_HOMOLOGACAO"), ({}, {"DT_HOMOLOGACAO": "2026-02-30"}, "DT_HOMOLOGACAO"),
    ({}, {"NR_LICITACAO": "7-A"}, "NR_LICITACAO"), ({}, {"NR_LICITACAO": "٧"}, "NR_LICITACAO"), ({}, {"TP_OBJETO": ""}, "TP_OBJETO"),
    ({}, {"LINK_LICITACON_CIDADAO": "javascript:alert(1)"}, "LINK_LICITACON_CIDADAO"),
    ({}, {"LINK_LICITACON_CIDADAO": LINK.replace("portal.tce.rs.gov.br", "exemplo.com")}, "LINK_LICITACON_CIDADAO"),
    ({}, {"LINK_LICITACON_CIDADAO": LINK.replace("https", "http")}, "LINK_LICITACON_CIDADAO"),
    ({}, {"LINK_LICITACON_CIDADAO": LINK + '"><img'}, "LINK_LICITACON_CIDADAO")])
def test_campo_fora_do_contrato_para_a_leitura(tmp_path, campos, da_licitacao, mensagem):
    with pytest.raises(l.LicitaconInvalido, match=mensagem):
        ler(zipar(tmp_path, [item(**campos)], [licitacao(**da_licitacao)]))


def test_o_erro_nao_arrasta_o_de_dentro(tmp_path):
    with pytest.raises(l.LicitaconInvalido) as erro:
        ler(zipar(tmp_path, [item()], [licitacao(DT_HOMOLOGACAO="2026-02-30")]))
    assert erro.value.__suppress_context__


def test_repeticao_para_a_leitura(tmp_path):
    with pytest.raises(l.LicitaconInvalido, match="linha 3: item repetido"):
        ler(zipar(tmp_path, [item(DS_ITEM="A"), item(DS_ITEM="B")]))
    with pytest.raises(l.LicitaconInvalido, match="linha 3: licitação repetida"):
        ler(zipar(tmp_path, [item()], [licitacao(), licitacao()]))
    with pytest.raises(l.LicitaconInvalido, match="linha 3: lote repetido"):
        ler(zipar(tmp_path, [item()], lotes=[lote(), lote()]))


@pytest.mark.parametrize("tabela", [l.LICITACAO, l.LOTE, l.ITEM])
def test_cabecalho_e_conferido_na_ordem(tmp_path, tabela):
    trocado = list(l.COLUNAS[tabela])
    trocado[0], trocado[1] = trocado[1], trocado[0]
    for cabecalho in (trocado, l.COLUNAS[tabela][:-1], (*l.COLUNAS[tabela], "NOVA")):
        with pytest.raises(l.LicitaconInvalido, match=f"{tabela}: o cabeçalho"):
            ler(zipar(tmp_path, [item()], **{tabela.removesuffix(".csv"): _csv([cabecalho])}))
    with pytest.raises(l.LicitaconInvalido, match=f"não tem {tabela}"):
        ler(zipar(tmp_path, [item()], **{tabela.removesuffix(".csv"): None}))


def test_linha_curta_codificacao_e_aspas(tmp_path):
    with pytest.raises(l.LicitaconInvalido, match="item.csv, linha 2: número de colunas"):
        ler(zipar(tmp_path, [item()[:-1]]))
    cabecalho = ",".join(l.COLUNAS[l.ITEM]).encode()
    for corpo in (cabecalho + b"\r\n\xff\xfe", cabecalho + b'\r\n"aberta'):
        with pytest.raises(l.LicitaconInvalido, match="não é um CSV em UTF-8"):
            ler(zipar(tmp_path, item=corpo))


def test_zip_ruim(tmp_path, monkeypatch):
    falso = tmp_path / "x.zip"
    falso.write_bytes(b"nada")
    with pytest.raises(l.LicitaconInvalido, match="zip íntegro"):
        ler(falso)
    with pytest.raises(l.LicitaconInvalido, match="não pôde ser lido"):
        ler(tmp_path / "outro.zip")
    certo = zipar(tmp_path, [item()])
    monkeypatch.setattr(l, "LIMITE_ABERTO", 10)
    with pytest.raises(l.LicitaconInvalido, match="grande demais"):
        ler(certo)


@pytest.mark.parametrize("tabela", [l.LICITACAO, l.LOTE, l.ITEM])
@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_tabela_em_outro_metodo_e_recusada_sem_abrir(tmp_path, monkeypatch, tabela, metodo, estragado):
    caminho = zipar(tmp_path, [item(DS_ITEM=NOMES_SECRETOS["pf"])])
    caminho.write_bytes(recomprimir(caminho.read_bytes(), metodo, estragado, tabela))
    conferir_recusa(monkeypatch, lambda: ler(caminho), l.LicitaconInvalido, f"^{tabela}: não está num zip íntegro$", [CPF, *PALAVRAS_SECRETAS])


def _corpo_do_item(linha: bytes) -> bytes:
    return ",".join(l.COLUNAS[l.ITEM]).encode() + b"\r\n" + linha


def test_linha_sem_quebra_acima_do_teto_para_sem_encher_a_memoria(tmp_path):
    gigante = 30_000_000
    caminho = zipar(tmp_path, item=_corpo_do_item(b"x" * gigante))
    assert caminho.stat().st_size < 100_000
    tracemalloc.start()
    try:
        with pytest.raises(l.LicitaconInvalido, match=f"^item.csv, linha 2: passa de {l.LIMITE_DA_LINHA} caracteres$"):
            ler(caminho)
        assert tracemalloc.get_traced_memory()[1] < gigante // 3
    finally:
        tracemalloc.stop()


def test_teto_conta_as_quebras_entre_aspas(tmp_path):
    """Cada campo é pequeno e cada quebra está entre aspas: para o CSV, tudo é uma linha só."""
    corpo = _corpo_do_item(b'"\n",' * (l.LIMITE_DA_LINHA // 2))
    with pytest.raises(l.LicitaconInvalido, match="^item.csv, linha 2: passa de"):
        ler(zipar(tmp_path, item=corpo))


def test_teto_e_por_linha_e_nao_pela_tabela(tmp_path, monkeypatch):
    itens = [item(numero, DS_ITEM="ARROZ\nBRANCO") for numero in range(1, 6)]
    caminho = zipar(tmp_path, itens)
    maior = max(len(_csv([linha]).decode("utf-8-sig")) for linha in (*l.COLUNAS.values(), licitacao(), lote(), *itens))
    monkeypatch.setattr(l, "LIMITE_DA_LINHA", maior)
    assert len(ler(caminho)[0]) == 5
    monkeypatch.setattr(l, "LIMITE_DA_LINHA", maior - 1)
    with pytest.raises(l.LicitaconInvalido, match="passa de"):
        ler(caminho)


def test_o_zip_nao_pode_estar_em_pasta_versionada():
    with pytest.raises(l.LicitaconInvalido, match="dados/"):
        ler(PASTA_RESULTADOS / "2026.csv.zip")


@pytest.mark.parametrize("campos", [{"NR_ITEM": CPF + "0"}, {"SG_UNIDADE_MEDIDA": NOMES_SECRETOS["pf"]}, {"QT_ITENS": NOMES_SECRETOS["mei"]}])
def test_a_mensagem_de_erro_nao_traz_o_conteudo(tmp_path, campos):
    with pytest.raises(l.LicitaconInvalido) as erro:
        ler(zipar(tmp_path, [item(**campos), item(**campos)]))
    rastro = "".join(traceback.format_exception(erro.value))
    assert CPF not in rastro and not any(palavra in rastro for palavra in PALAVRAS_SECRETAS)
