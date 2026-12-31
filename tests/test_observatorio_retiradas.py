"""Pedidos de retirada: o arquivo local, o que ele tira da coleta nova e das classes mantidas, e a prova de que nada volta.

Fornecedores e pedidos fictícios. Sem rede.
"""
import json
import re
import socket
import traceback
from dataclasses import replace
from pathlib import Path

import pytest

from investigacao import privacidade as p
from observatorio import acervo, coletar, exportar, fornecedores, gerar, precos, retiradas, site
from observatorio.retiradas import NENHUMA, Retiradas, RetiradasInvalidas
from tests import ficticio
from tests.ficticio import DISTRIBUIDORA, HOSTIL, INDUSTRIA, registro
from tests.test_observatorio_acervo import (A, B, NOVOS_DE_A, REGISTROS_DE_A, REGISTROS_DE_B, cadastro, carga, da_classe, dados, de_b,
                                            grupo_de, linhas_de, publicar, segredos_em, sem_nome)
from tests.test_observatorio_coletar import Fonte, ler, rodar

OUTRA_FILIAL = ficticio.cnpj("334445550002")
FORA_DA_CARGA = ficticio.cnpj("334445550099")  # filial que nunca vendeu nada
PROTOCOLO, MOTIVO = "PROTOCOLO-SIGILOSO", "motivo que ninguém pode ler"
SEM_NOME = {"fornecedor_classe": p.SEM_CONFIRMACAO, "fornecedor_documento": None, "fornecedor_nome": None}
DA_DISTRIBUIDORA = (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, "DISTRIBUIDORA", DISTRIBUIDORA, OUTRA_FILIAL)


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def arquivo(pasta: Path, *pedidos: dict, nome: str = "retiradas.json") -> Path:
    caminho = pasta / nome
    caminho.write_text(json.dumps({"versao": 1, "pedidos": list(pedidos)}, ensure_ascii=False), encoding="utf-8")
    return caminho


def de_cnpj(*raizes: str) -> Retiradas:
    return Retiradas(raizes=frozenset(raizes), pedidos=1)


def de_registro(*registros: int) -> Retiradas:
    return Retiradas(registros=frozenset(registros), pedidos=1)


@pytest.fixture(scope="module")
def so_a(tmp_path_factory):
    return publicar(tmp_path_factory.mktemp("a"), carga(REGISTROS_DE_A, A), cadastro())


@pytest.fixture(scope="module")
def tudo(tmp_path_factory):
    return publicar(tmp_path_factory.mktemp("tudo"), carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), cadastro())


@pytest.fixture(scope="function")
def so_a_com_retirada(tmp_path_factory):
    return publicar(tmp_path_factory.mktemp("ar"), carga(REGISTROS_DE_A, A), cadastro(), pedidos=de_cnpj("33444555"))


# ---------- o arquivo ----------

def test_arquivo_aceita_cnpj_raiz_e_registro(tmp_path):
    lidas = retiradas.carregar(arquivo(
        tmp_path,
        {"protocolo": PROTOCOLO, "data": "2026-12-24", "motivo": MOTIVO, "cnpjs": [site.cnpj(DISTRIBUIDORA), INDUSTRIA]},
        {"cnpjs": ["77.888.999"], "registros": [1, 2]}, {"registros": [2]}))
    assert lidas == Retiradas(frozenset({"33444555", "22333444", "77888999"}), frozenset({1, 2}), 3)


def test_arquivo_aceita_cnpj_com_letra_e_marca_de_utf8(tmp_path):
    """O CNPJ alfanumérico vale desde julho de 2026. O Bloco de Notas pode gravar a marca no começo do arquivo."""
    caminho = arquivo(tmp_path, {"cnpjs": ["12abc345"]})
    caminho.write_text(caminho.read_text(encoding="utf-8"), encoding="utf-8-sig")
    assert retiradas.carregar(caminho).raizes == {"12ABC345"}


def test_arquivo_sem_pedido_nao_tira_nada(tmp_path):
    assert retiradas.carregar(arquivo(tmp_path)) == NENHUMA


def test_conteudo_nao_aparece_quando_o_objeto_vai_para_um_log(tmp_path):
    lidas = retiradas.carregar(arquivo(tmp_path, {"protocolo": PROTOCOLO, "cnpjs": [DISTRIBUIDORA], "registros": [987654]}))
    assert repr(lidas) == "Retiradas()"
    assert not hasattr(lidas, "protocolo")


ERRADO = DISTRIBUIDORA[:-1] + str((int(DISTRIBUIDORA[-1]) + 1) % 10)
INVALIDOS = {
    "vazio": "", "quebrado": f'{{"versao": 1, "pedidos": [{{"cnpjs": ["{DISTRIBUIDORA}"]', "lista": f'["{DISTRIBUIDORA}"]',
    "aninhado": "[" * 100_000,
    "sem-versao": {"pedidos": []}, "outra-versao": {"versao": 2, "pedidos": []}, "versao-logica": {"versao": True, "pedidos": []},
    "versao-quebrada": {"versao": 1.0, "pedidos": []},
    "sem-pedidos": {"versao": 1}, "campo-a-mais": {"versao": 1, "pedidos": [], DISTRIBUIDORA: 1},
    "pedidos-em-objeto": {"versao": 1, "pedidos": {"cnpjs": [DISTRIBUIDORA]}},
    "pedido-em-texto": {"versao": 1, "pedidos": [DISTRIBUIDORA]},
    "campo-errado": {"versao": 1, "pedidos": [{"cnpj": [DISTRIBUIDORA]}]},
    "campo-com-dado": {"versao": 1, "pedidos": [{"registros": [1], DISTRIBUIDORA: ""}]},
    "pedido-vazio": {"versao": 1, "pedidos": [{"protocolo": PROTOCOLO}]},
    "listas-vazias": {"versao": 1, "pedidos": [{"cnpjs": [], "registros": []}]},
    "cnpj-fora-da-lista": {"versao": 1, "pedidos": [{"cnpjs": DISTRIBUIDORA}]},
    "digito-errado": {"versao": 1, "pedidos": [{"cnpjs": [ERRADO]}]},
    "cnpj-em-numero": {"versao": 1, "pedidos": [{"cnpjs": [int(DISTRIBUIDORA)]}]},
    "cpf": {"versao": 1, "pedidos": [{"cnpjs": [ficticio.CPF]}]},
    "nome": {"versao": 1, "pedidos": [{"cnpjs": ["DISTRIBUIDORA MODELO LTDA"]}]},
    "nulo": {"versao": 1, "pedidos": [{"cnpjs": [None]}]},
    "registro-em-texto": {"versao": 1, "pedidos": [{"registros": [DISTRIBUIDORA]}]},
    "registro-quebrado": {"versao": 1, "pedidos": [{"registros": [1.5]}]},
    "registro-logico": {"versao": 1, "pedidos": [{"registros": [True]}]},
    "registro-negativo": {"versao": 1, "pedidos": [{"registros": [-987654]}]},
    "data-errada": {"versao": 1, "pedidos": [{"data": f"24/12/2026 {PROTOCOLO}", "registros": [1]}]},
    "data-sem-traco": {"versao": 1, "pedidos": [{"data": "20261224", "registros": [1]}]},
    "motivo-em-lista": {"versao": 1, "pedidos": [{"motivo": [MOTIVO], "registros": [1]}]},
    "chave-repetida": f'{{"versao": 1, "pedidos": [{{"cnpjs": ["{DISTRIBUIDORA}"], "cnpjs": ["22333444"]}}]}}',
}
DO_ARQUIVO = (*DA_DISTRIBUIDORA, ERRADO, DISTRIBUIDORA[:8], "22333444", PROTOCOLO, MOTIVO.upper(), "987654", "24/12", "MODELO", "SEGREDO")


def nada_do_arquivo_em(texto: str) -> bool:
    return not [trecho for trecho in DO_ARQUIVO if trecho in texto.upper()]


@pytest.mark.parametrize("conteudo", INVALIDOS.values(), ids=INVALIDOS.keys())
def test_arquivo_invalido_e_recusado_sem_mostrar_o_conteudo(tmp_path, conteudo):
    caminho = tmp_path / "segredo.json"
    caminho.write_text(conteudo if isinstance(conteudo, str) else json.dumps(conteudo, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RetiradasInvalidas, match="arquivo de retiradas") as erro:
        retiradas.carregar(caminho)
    # O rastro que o Python imprime também não pode trazer a exceção de origem, que cita o conteúdo.
    assert nada_do_arquivo_em("".join(traceback.format_exception(erro.value)).replace(str(Path(__file__)), ""))


@pytest.mark.parametrize("estrago", [lambda c: None, lambda c: c.mkdir(), lambda c: c.write_bytes(b'{"versao": "\xff\xfe"}')],
                         ids=["ausente", "pasta", "outra-codificacao"])
def test_arquivo_que_nao_da_para_ler_e_recusado(tmp_path, estrago):
    caminho = tmp_path / "segredo.json"
    estrago(caminho)
    with pytest.raises(RetiradasInvalidas) as erro:
        retiradas.carregar(caminho)
    assert "segredo" not in "".join(traceback.format_exception(erro.value))


def test_mensagem_diz_em_que_pedido_esta_o_erro(tmp_path):
    with pytest.raises(RetiradasInvalidas, match=r"pedido 2, item 3 de cnpjs"):
        retiradas.carregar(arquivo(tmp_path, {"registros": [1]}, {"cnpjs": [DISTRIBUIDORA, INDUSTRIA, ERRADO]}))


def test_dentro_do_repositorio_o_arquivo_so_fica_em_dados(tmp_path, monkeypatch):
    raiz = tmp_path / "repositorio"
    monkeypatch.setattr(retiradas, "PASTA_DADOS", raiz / "dados")
    for pasta in ("dados/lgpd", "build/site", "docs", "dados-publicos"):
        (raiz / pasta).mkdir(parents=True)
    assert retiradas.carregar(arquivo(raiz / "dados" / "lgpd", {"registros": [1]})).registros == {1}
    assert retiradas.carregar(arquivo(tmp_path, {"registros": [1]})).registros == {1}
    for pasta in (".", "build/site", "docs", "dados-publicos", "dados/../docs"):
        with pytest.raises(RetiradasInvalidas, match="dados/"):
            retiradas.carregar(arquivo(raiz / pasta, {"registros": [1]}))


def test_a_pasta_dados_e_mesmo_a_que_o_git_ignora():
    assert retiradas.PASTA_DADOS == coletar.RAIZ / "dados"
    assert "dados/" in (coletar.RAIZ / ".gitignore").read_text(encoding="utf-8").splitlines()


# ---------- coleta nova ----------

# A pessoa física com uma marca que não tem nada a ver com o nome dela: só um pedido a tira.
COM_MARCA_NEUTRA = [*REGISTROS_DE_A, registro(60, niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["pf"], marca="OUTRA")]


@pytest.fixture(scope="module")
def com_marca(tmp_path_factory):
    return publicar(tmp_path_factory.mktemp("m"), carga(COM_MARCA_NEUTRA, A), cadastro())


def test_retirada_por_cnpj_tira_o_nome_de_todas_as_linhas(tmp_path, tudo):
    rodada = publicar(tmp_path, carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), cadastro(), pedidos=de_cnpj("33444555"))
    antes, depois = linhas_de(tudo.anexos), linhas_de(rodada.anexos)
    dela = {chave for chave, linha in antes.items() if linha["fornecedor_documento"] == DISTRIBUIDORA}
    assert len(dela) > 40 and {antes[chave]["classe"] for chave in dela} == {A, B}
    for chave in antes:
        assert depois[chave] == {**antes[chave], **(SEM_NOME if chave in dela else {})}  # preço, quantidade, órgão e link ficam
    assert segredos_em(tmp_path, DA_DISTRIBUIDORA) == []
    novo, velho = grupo_de(rodada, "500"), grupo_de(tudo, "500")
    assert (novo["resumo"], novo["quem_fornece"]["fornecedores"]) == (velho["resumo"], velho["quem_fornece"]["fornecedores"])
    assert sem_nome(rodada, "500")[p.SEM_CONFIRMACAO][0] == sem_nome(tudo, "500")[p.SEM_CONFIRMACAO][0] + 1
    assert ler(rodada.site / "dados/conciliacao.json") == ler(tudo.site / "dados/conciliacao.json")
    assert coletar.verificar_release(rodada.anexos)["registros"] == len(antes)
    assert rodada.medidas["retiradas"] == {"pedidos": 1, "cnpjs_basicos": 1, "registros": 0, "registros_fora_do_acervo": 0}
    assert "retiradas" not in tudo.medidas


def test_retirada_de_um_cnpj_vale_para_as_filiais(tmp_path):
    da_carga = carga([registro(1), registro(2, niFornecedor=OUTRA_FILIAL), registro(3, niFornecedor=INDUSTRIA)], A)
    pedidos = retiradas.carregar(arquivo(tmp_path, {"cnpjs": [OUTRA_FILIAL]}))
    rodada = publicar(tmp_path / "r", da_carga, cadastro(), pedidos=pedidos)
    assert {c: linha["fornecedor_documento"] for c, linha in linhas_de(rodada.anexos).items()} == {1: None, 2: None, 3: INDUSTRIA}
    assert sem_nome(rodada, "500") == {p.SEM_CONFIRMACAO: (2, 2)}  # cada CNPJ continua contando como um fornecedor
    assert segredos_em(tmp_path / "r", (DISTRIBUIDORA, OUTRA_FILIAL)) == []


def test_razao_social_do_retirado_sai_da_marca_dos_outros(tmp_path):
    """Inclusive a que só o cadastro conhece."""
    industria = {"niFornecedor": INDUSTRIA, "nomeFornecedor": "INDUSTRIA EXEMPLO S/A"}
    registros = [registro(1, nomeFornecedor="NOME ANTIGO LTDA", marca="Antigo"), registro(2, **industria, marca="Distribuidora Modelo Ltda"),
                 registro(3, **industria, marca="nome antigo ltda"), registro(4, **industria, marca="OUTRA")]
    rodada = publicar(tmp_path, carga(registros, A), cadastro(), pedidos=de_cnpj("33444555"))
    assert {chave: linha["marca"] for chave, linha in linhas_de(rodada.anexos).items()} == {1: None, 2: None, 3: None, 4: "OUTRA"}
    assert segredos_em(tmp_path, (DISTRIBUIDORA, "DISTRIBUIDORA", "ANTIGO")) == []


def test_pedido_de_quem_ja_estava_sem_nome_tira_da_marca_o_nome_que_so_o_cadastro_traz(tmp_path):
    registros = [registro(1, niFornecedor=ficticio.MEI, nomeFornecedor=f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}"),
                 registro(2, marca="Zulmira Escondida")]
    do_mes = replace(cadastro(), ler_razoes_sociais=lambda _: ficticio.razoes({**ficticio.RAZOES_SOCIAIS, "66777888": "66.777.888 ZULMIRA ESCONDIDA"}))
    sem = publicar(tmp_path / "sem", carga(registros, A), do_mes)
    com = publicar(tmp_path / "com", carga(registros, A), do_mes, pedidos=de_cnpj("66777888"))
    assert linhas_de(sem.anexos)[2]["marca"] == "Zulmira Escondida"  # só a leitura do cadastro, que o pedido causa, a reconhece
    assert linhas_de(com.anexos)[2]["marca"] is None and segredos_em(tmp_path / "com", ("ZULMIRA",)) == []


def test_quem_ja_estava_sem_nome_continua_na_mesma_classe(tmp_path, so_a):
    """Mudar a classe do MEI ou da pessoa física diria quem pediu. Os arquivos saem iguais aos de antes do pedido."""
    pedidos = Retiradas(frozenset({ficticio.MEI[:8], ficticio.SLU[:8]}), frozenset({41, 48}), 2)  # 41 e 48 já saíam sem marca
    rodada = publicar(tmp_path, carga(REGISTROS_DE_A, A), cadastro(), pedidos=pedidos)
    assert dados(rodada.site) == dados(so_a.site)
    assert (rodada.site / "metodologia.html").read_bytes() == (so_a.site / "metodologia.html").read_bytes()


def test_retirada_por_registro_so_muda_aquela_linha(tmp_path, com_marca):
    rodada = publicar(tmp_path, carga(COM_MARCA_NEUTRA, A), cadastro(), pedidos=de_registro(1, 60, 999))
    antes, depois = linhas_de(com_marca.anexos), linhas_de(rodada.anexos)
    assert depois[1] == {**antes[1], **SEM_NOME, "marca": None}
    assert (antes[60]["fornecedor_classe"], antes[60]["marca"]) == (p.PESSOA_FISICA, "OUTRA")
    assert depois[60] == {**antes[60], "marca": None}  # quem já não tinha nome perde só a marca
    assert {chave for chave in antes if antes[chave] != depois[chave]} == {1, 60}
    assert depois[2]["fornecedor_documento"] == DISTRIBUIDORA  # nas outras compras ela continua com nome
    # O registro retirado conta como um fornecedor à parte: ligá-lo aos outros diria de quem ele é.
    novo, velho = grupo_de(rodada, "500")["quem_fornece"], grupo_de(com_marca, "500")["quem_fornece"]
    assert (novo["fornecedores"], novo["precos"]) == (velho["fornecedores"] + 1, velho["precos"])
    assert ler(rodada.site / "dados/conciliacao.json") == ler(com_marca.site / "dados/conciliacao.json")
    assert rodada.medidas["retiradas"] == {"pedidos": 1, "cnpjs_basicos": 0, "registros": 3, "registros_fora_do_acervo": 1}


@pytest.mark.parametrize("nomes,no_cadastro,esperado", [
    (("ZIRCONIA NOME LTDA", "NOME QUE FICA LTDA"), None, "NOME QUE FICA LTDA"),                  # seria o da compra mais recente
    (("ZIRCONIA NOME LTDA", "NOME QUE FICA LTDA"), "TERCEIRO NOME LTDA", "NOME QUE FICA LTDA"),  # seria o do cadastro
    (("ZIRCONIA NOME LTDA", ""), "TERCEIRO NOME LTDA", "TERCEIRO NOME LTDA"),                    # só o retirado trazia razão social
    (("ZIRCONIA NOME LTDA", ""), None, None),                                                     # e o cadastro também não traz
], ids=["mais-recente", "do-cadastro", "sem-outro", "sem-nenhum"])
def test_nome_do_registro_retirado_nao_decide_o_das_outras_linhas(tmp_path, nomes, no_cadastro, esperado):
    registros = [registro(1, nomeFornecedor=nomes[0], dataCompra="2026-06-01"), registro(2, nomeFornecedor=nomes[1], dataCompra="2026-01-01")]
    do_mes = replace(cadastro(), ler_razoes_sociais=lambda _: ficticio.razoes({"33444555": no_cadastro} if no_cadastro else {}))
    rodada = publicar(tmp_path, carga(registros, A), do_mes, pedidos=de_registro(1))
    linhas = linhas_de(rodada.anexos)
    assert (linhas[1]["fornecedor_nome"], linhas[2]["fornecedor_nome"]) == (None, esperado)
    assert linhas[2]["fornecedor_classe"] == (p.PESSOA_JURIDICA if esperado else p.SEM_CONFIRMACAO)
    assert segredos_em(tmp_path, ("ZIRCONIA",)) == []


def test_fornecedor_com_todos_os_registros_retirados_some_da_lista(tmp_path, so_a):
    assert HOSTIL in str(linhas_de(so_a.anexos)[49])
    rodada = publicar(tmp_path, carga(REGISTROS_DE_A, A), cadastro(), pedidos=de_registro(49))
    assert segredos_em(tmp_path, (HOSTIL,)) == []
    assert len(grupo_de(rodada, "500")["quem_fornece"]["com_nome"]) == len(grupo_de(so_a, "500")["quem_fornece"]["com_nome"]) - 1


def test_retirada_sem_o_cadastro_do_cnpj(tmp_path):
    rodada = publicar(tmp_path, carga(REGISTROS_DE_A, A), fornecedores.SEM_CADASTRO, pedidos=de_cnpj("33444555"))
    assert segredos_em(tmp_path, DA_DISTRIBUIDORA) == [] and ler(rodada.anexos / acervo.CLASSES)["retiradas"] is True


# ---------- classes mantidas ----------

@pytest.mark.parametrize("novos,do_mes", [
    (REGISTROS_DE_B, cadastro("2026-12")),                                                                   # ela também está em B
    ([de_b(201, niFornecedor=INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A")], cadastro("2026-12")),      # só está na mantida
    (REGISTROS_DE_B, fornecedores.SEM_CADASTRO),
], ids=["nas-duas", "so-na-mantida", "sem-cadastro"])
def test_retirada_vale_para_a_classe_mantida(tmp_path, so_a, novos, do_mes):
    segunda = publicar(tmp_path, carga(novos, B), do_mes, so_a.anexos, de_cnpj("33444555"))
    antes, depois = linhas_de(so_a.anexos), linhas_de(segunda.anexos)
    dela = {chave for chave, linha in antes.items() if linha["fornecedor_documento"] == DISTRIBUIDORA}
    for chave in antes:
        assert depois[chave] == {**antes[chave], **(SEM_NOME if chave in dela else {})}
    assert segredos_em(tmp_path, DA_DISTRIBUIDORA) == []
    assert sem_nome(segunda, "500")[p.SEM_CONFIRMACAO][0] == sem_nome(so_a, "500")[p.SEM_CONFIRMACAO][0] + 1
    assert ler(segunda.site / "dados/conciliacao.json")["fechou"] is True


def test_retirada_por_registro_na_classe_mantida(tmp_path, com_marca):
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro(), com_marca.anexos, de_registro(1, 2, 60, 201))
    direta = publicar(tmp_path / "d", carga(COM_MARCA_NEUTRA + REGISTROS_DE_B, A, B), cadastro(), pedidos=de_registro(1, 2, 60, 201))
    linhas = linhas_de(segunda.anexos)
    assert linhas == linhas_de(direta.anexos)
    assert {chave for chave in (1, 2, 3, 60, 201, 202) if linhas[chave]["marca"] is None} == {1, 2, 60, 201}
    assert linhas[3]["fornecedor_documento"] == linhas[202]["fornecedor_documento"] == DISTRIBUIDORA
    for pdm in ("500", "600"):
        assert grupo_de(segunda, pdm)["quem_fornece"] == grupo_de(direta, pdm)["quem_fornece"]
    assert segunda.medidas["versao_anterior"]["perderam_o_nome"] == {"fornecedores": 0, "registros": 2, "marcas": 3}


def test_o_retirado_nao_volta_nas_rodadas_seguintes(tmp_path, so_a_com_retirada):
    """Duas rodadas depois, com a classe mantida e com ela coletada de novo."""
    pedidos = de_cnpj("33444555")
    segunda = publicar(tmp_path / "2", carga(REGISTROS_DE_B, B), cadastro("2026-12"), so_a_com_retirada.anexos, pedidos)
    terceira = publicar(tmp_path / "3", carga(NOVOS_DE_A, A), cadastro("2026-12"), segunda.anexos, pedidos)
    assert segredos_em(tmp_path, DA_DISTRIBUIDORA) == []
    assert da_classe(terceira, B) == da_classe(segunda, B)
    assert segunda.medidas["versao_anterior"]["perderam_o_nome"]["registros"] == 0  # em A ela já não tinha nome
    assert all(ler(rodada.anexos / acervo.CLASSES)["retiradas"] is True for rodada in (so_a_com_retirada, segunda, terceira))


def test_versao_guarda_so_que_houve_pedidos(so_a, so_a_com_retirada):
    """Nem quantos são: o resto do arquivo é o que já sairia sem o sinal."""
    com, sem = (ler(rodada.anexos / acervo.CLASSES) for rodada in (so_a_com_retirada, so_a))
    assert (com["retiradas"], sem["retiradas"]) == (True, False) and com.keys() == sem.keys()
    assert not re.search("retirad", "".join(a.read_text(encoding="utf-8") for a in (so_a_com_retirada.site / "dados").rglob("*.json")))


@pytest.mark.parametrize("comando", ["gerar", "preparar-release"])
@pytest.mark.parametrize("com_arquivo_vazio", [False, True])
def test_base_com_retiradas_nao_roda_sem_o_arquivo(tmp_path, so_a_com_retirada, monkeypatch, capsys, comando, com_arquivo_vazio):
    monkeypatch.setattr(coletar, "carregar_carga", lambda pasta: pytest.fail("leu a coleta antes de recusar"))
    opcoes = ["--coleta", str(tmp_path / "coleta"), "--sem-cadastro", "--base-release", str(so_a_com_retirada.anexos),
              *(["--retiradas", str(arquivo(tmp_path))] if com_arquivo_vazio else [])]
    if comando == "gerar":
        with pytest.raises(acervo.AcumuloInvalido, match="--retiradas"):
            gerar.main([*opcoes, "--saida", str(tmp_path / "site")])
    else:
        argumentos = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos"), *opcoes]
        assert coletar.main(argumentos) == coletar.SAIDA_ERRO and "--retiradas" in capsys.readouterr().err


# ---------- guarda ----------

@pytest.mark.parametrize("texto", [
    DISTRIBUIDORA, f"CNPJ {DISTRIBUIDORA}", site.cnpj(DISTRIBUIDORA), OUTRA_FILIAL, FORA_DA_CARGA, f"filial {site.cnpj(FORA_DA_CARGA)}.",
    "raiz 33.444.555", "Distribuidora Modelo Ltda", "vendido por DISTRIBUIDORA  MODELO, LTDA."])
def test_guarda_acusa_o_retirado_mesmo_que_ele_nao_esteja_na_carga(texto):
    registros = precos.juntar([[registro(1, niFornecedor=INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A")]])["registros"]
    com = fornecedores.identificar(registros, cadastro(), de_cnpj("33444555")).guarda
    assert com.achado(texto) and com.com().achado(texto)
    assert fornecedores.identificar(registros, cadastro()).guarda.achado(texto) is None


def test_guarda_acusa_a_raiz_com_letras_e_pontos():
    """O CNPJ com letras vale desde julho de 2026."""
    guarda = fornecedores.Guarda(raizes_retiradas=["12ABC345"])
    for texto in ("raiz 12.ABC.345", "12.abc.345", "CNPJ:12.ABC.345/", "CNPJ12.ABC.345", "12.ABC.345LTDA"):  # colada numa palavra também
        assert guarda.achado(texto) == "raiz de CNPJ"
    assert guarda.achado("12.ABD.345") is None and fornecedores.Guarda().achado("12.ABC.345") is None


@pytest.mark.parametrize("texto", ["33444555", "registro 33444555", "0133444555000112", INDUSTRIA, "INDUSTRIA EXEMPLO S/A"])
def test_guarda_nao_confunde_o_retirado_com_outro_numero(texto):
    """Oito algarismos sozinhos são também um número de registro."""
    guarda = fornecedores.Guarda(nomes_mascarados=["DISTRIBUIDORA MODELO LTDA"], raizes_retiradas=["33444555"])
    assert guarda.achado(texto) is None


@pytest.mark.parametrize("escapa", [DISTRIBUIDORA, site.cnpj(FORA_DA_CARGA), "Distribuidora Modelo Ltda"])
def test_retirado_que_escapa_para_uma_pagina_para_a_geracao(tmp_path, monkeypatch, escapa):
    original = site.pagina_dos_materiais
    monkeypatch.setattr(site, "pagina_dos_materiais", lambda indice: original(indice).replace("</h1>", f" {escapa}</h1>"))
    with pytest.raises(exportar.DadoPessoalNaSaida, match="materiais.html") as erro:
        gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "site", pedidos=de_cnpj("33444555"))
    assert nada_do_arquivo_em(str(erro.value)) and list(tmp_path.iterdir()) == []


def test_se_a_regra_falhasse_a_varredura_ainda_pararia_a_geracao(tmp_path, monkeypatch):
    original = fornecedores.identificar

    def sem_tirar(registros, do_mes, pedidos):
        """Os nomes de quem não pediu nada, com a guarda de quem pediu."""
        return replace(original(registros, do_mes), guarda=original(registros, do_mes, pedidos).guarda)
    monkeypatch.setattr(fornecedores, "identificar", sem_tirar)
    with pytest.raises(exportar.DadoPessoalNaSaida) as erro:
        gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "site", pedidos=de_cnpj("33444555"))
    assert nada_do_arquivo_em(str(erro.value)) and list(tmp_path.iterdir()) == []


# ---------- anexos e linha de comando ----------

def _tratados(pedidos: Retiradas) -> exportar.Tratados:
    return gerar.tratar(carga(REGISTROS_DE_A, A), cadastro(), pedidos=pedidos)


@pytest.mark.parametrize("na_geracao,nos_anexos,erro", [
    (NENHUMA, de_cnpj("33444555"), exportar.DadoPessoalNaSaida),      # o site saiu com o nome
    (de_cnpj("33444555"), NENHUMA, coletar.ReleaseInvalido),
    (de_cnpj("33444555"), de_cnpj("22333444"), exportar.DadoPessoalNaSaida),
    (NENHUMA, de_registro(1), coletar.ReleaseInvalido),
    (de_registro(1), NENHUMA, coletar.ReleaseInvalido),
    (de_registro(1), de_registro(2), coletar.ReleaseInvalido),
], ids=["cnpj-faltou-na-geracao", "cnpj-faltou-nos-anexos", "outro-cnpj", "registro-faltou-na-geracao", "registro-faltou-nos-anexos",
        "outro-registro"])
def test_release_exige_as_retiradas_da_geracao(tmp_path, na_geracao, nos_anexos, erro, monkeypatch):
    gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "site", pedidos=na_geracao)
    # Simula outra máquina sem o histórico da geração para exercitar também a conferência do conteúdo.
    monkeypatch.setattr(retiradas, "HISTORICO", tmp_path / "outra" / "historico.json")
    with pytest.raises(erro) as parada:
        coletar.preparar_release(tmp_path / "site", tmp_path / "anexos", _tratados(nos_anexos))
    assert nada_do_arquivo_em(str(parada.value)) and not (tmp_path / "anexos").exists()


def test_comandos_de_ponta_a_ponta_nao_mostram_nada_do_arquivo(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda *_: cadastro())
    rodar(tmp_path / "coleta", Fonte(), classes=[A, B])
    pedidos = arquivo(tmp_path, {"protocolo": PROTOCOLO, "motivo": MOTIVO, "cnpjs": [DISTRIBUIDORA], "registros": [31]}, nome="segredo.json")
    da_rodada = ["--coleta", str(tmp_path / "coleta")]
    com = [*da_rodada, "--retiradas", str(pedidos)]
    capsys.readouterr()
    assert gerar.main([*com, "--saida", str(tmp_path / "s" / "site")]) == 0
    preparar = ["preparar-release", "--site", str(tmp_path / "s" / "site"), "--destino", str(tmp_path / "s" / "anexos")]
    assert coletar.main([*preparar, *da_rodada]) == coletar.SAIDA_ERRO  # faltou o arquivo
    assert "--retiradas" in (recusa := capsys.readouterr()).err
    assert coletar.main([*preparar, *com]) == 0
    assert coletar.main(["verificar-release", str(tmp_path / "s" / "anexos")]) == 0
    saida = capsys.readouterr()
    assert "retiradas" not in saida.out and "retiradas" not in ler(tmp_path / "s" / "site-medidas.json")
    assert nada_do_arquivo_em(recusa.out + recusa.err + saida.out + saida.err)
    # O site, os anexos e as medidas: nem o pedido, nem quem pediu.
    assert segredos_em(tmp_path / "s", (*DA_DISTRIBUIDORA, PROTOCOLO, MOTIVO, "segredo.json")) == []
    assert linhas_de(tmp_path / "s" / "anexos")[31]["fornecedor_nome"] is None


@pytest.mark.parametrize("registros,avisa", [([31], False), ([31, 987654], True)])
def test_registro_que_nao_esta_no_acervo_vira_aviso_sem_numero(tmp_path, capsys, monkeypatch, registros, avisa):
    """Um número digitado errado não tira nome de ninguém, e quem atende o pedido precisa saber."""
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda *_: cadastro())
    rodar(tmp_path / "coleta", Fonte(), classes=[A, B])
    pedidos = arquivo(tmp_path, {"registros": registros})
    capsys.readouterr()
    assert gerar.main(["--coleta", str(tmp_path / "coleta"), "--retiradas", str(pedidos), "--saida", str(tmp_path / "s" / "site")]) == 0
    saida = capsys.readouterr()
    assert ("não está neste acervo" in saida.err) is avisa
    assert "987654" not in saida.out + saida.err


@pytest.mark.parametrize("comando", ["gerar", "preparar-release"])
def test_arquivo_invalido_para_o_comando_antes_de_qualquer_leitura(tmp_path, capsys, monkeypatch, comando):
    for modulo, nome in ((coletar, "carregar_carga"), (coletar, "carregar_base"), (gerar, "carga_do_cache")):
        monkeypatch.setattr(modulo, nome, lambda *_: pytest.fail("leu os dados com um arquivo de retiradas inválido"))
    opcoes = ["--base-release", str(tmp_path / "base"), "--retiradas", str(arquivo(tmp_path, {"cnpjs": [ERRADO]}, nome="segredo.json"))]
    if comando == "gerar":
        with pytest.raises(SystemExit) as parada:
            gerar.main([*opcoes, "--saida", str(tmp_path / "site")])
        assert parada.value.code == 2
    else:
        argumentos = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos"), *opcoes]
        assert coletar.main(argumentos) == coletar.SAIDA_ERRO
    saida = capsys.readouterr()
    assert "pedido 1, item 1 de cnpjs" in saida.err and nada_do_arquivo_em(saida.out + saida.err)
    assert {caminho.name for caminho in tmp_path.iterdir()} == {"segredo.json"}


def test_metodologia_diz_que_ha_nome_retirado_sem_dizer_se_houve_pedido(so_a, so_a_com_retirada):
    """O texto é o mesmo com e sem pedidos."""
    textos = [" ".join((rodada.site / "metodologia.html").read_text(encoding="utf-8").split()) for rodada in (so_a, so_a_com_retirada)]
    assert "ou o nome saiu a pedido" in textos[0] and textos[0] == textos[1]


# ---------- continuidade entre gerações ----------

@pytest.mark.parametrize("base", [False, True])
@pytest.mark.parametrize("caso", ["ausente", "vazio", "outro", "parcial"])
def test_pedido_omitido_para_todas_as_entradas(tmp_path, historico_privado, monkeypatch, capsys, base, caso):
    completa = retiradas.carregar(arquivo(tmp_path, {"cnpjs": [DISTRIBUIDORA], "registros": [31, 999]}))
    carga_a = carga(REGISTROS_DE_A, A)
    desatualizado = gerar.tratar(carga_a, cadastro())
    primeira = publicar(tmp_path / "primeira", carga_a, cadastro(), pedidos=completa)
    copia = historico_privado.read_bytes()
    site_antes = dados(primeira.site)
    anterior = coletar.carregar_base(primeira.anexos) if base else None
    opcoes = ["--base-release", str(primeira.anexos)] if base else []
    pedidos = NENHUMA
    if caso != "ausente":
        lista = {"vazio": [], "outro": [{"cnpjs": [INDUSTRIA]}],
                 "parcial": [{"cnpjs": [DISTRIBUIDORA], "registros": [31]}]}[caso]
        caminho = arquivo(tmp_path, *lista)
        opcoes.extend(["--retiradas", str(caminho)])
        pedidos = retiradas.carregar(caminho)
    monkeypatch.setattr(gerar, "carga_do_cache", lambda: pytest.fail("leu a carga"))
    monkeypatch.setattr(exportar, "tratar", lambda *_: pytest.fail("começou a tratar"))
    destino = tmp_path / "versao"
    for chamada in (
        lambda: gerar.entrada(base=primeira.anexos if base else None, pedidos=pedidos),
        lambda: gerar.tratar(carga_a, cadastro(), anterior, pedidos),
        lambda: gerar.gerar(carga_a, cadastro(), primeira.site, anterior=anterior, pedidos=pedidos),
        lambda: gerar.main(["--saida", str(primeira.site), *opcoes]),
        lambda: coletar.preparar_release(primeira.site, destino, desatualizado),
    ):
        with pytest.raises(acervo.AcumuloInvalido, match="Falta pedido") as erro:
            chamada()
        assert nada_do_arquivo_em(str(erro.value)) and "999" not in str(erro.value)
    assert coletar.main(["preparar-release", "--site", str(primeira.site), "--destino", str(destino), *opcoes]) == coletar.SAIDA_ERRO
    assert "Falta pedido" in capsys.readouterr().err
    assert historico_privado.read_bytes() == copia and dados(primeira.site) == site_antes and not destino.exists()


def test_pedidos_cumulativos_nao_alteram_precos(tmp_path, historico_privado, so_a):
    controle = publicar(tmp_path / "controle", carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), cadastro(), so_a.anexos)
    primeira = publicar(tmp_path / "primeira", carga(REGISTROS_DE_A, A), cadastro(),
                        pedidos=retiradas.carregar(arquivo(tmp_path, {"cnpjs": [DISTRIBUIDORA], "protocolo": PROTOCOLO})))
    ambos = retiradas.carregar(arquivo(tmp_path, {"cnpjs": [DISTRIBUIDORA[:8]]}, {"registros": [31]}))
    segunda = publicar(tmp_path / "segunda", carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), cadastro(), primeira.anexos, ambos)
    assert segredos_em(tmp_path / "segunda", DA_DISTRIBUIDORA) == []
    assert ler(historico_privado) == {"versao": 1, "raizes": [DISTRIBUIDORA[:8]], "registros": [31]}
    assert repr(ambos) == "Retiradas()"
    # A referência da versão anterior difere, pois uma delas já ocultava o nome.
    antes, depois = (ler(r.site / "dados/conciliacao.json") for r in (controle, segunda))
    assert antes["fechou"] and depois["fechou"]
    for campo in ("registros_gravados", "valor_gravado", "por_pdm"):
        assert antes[campo] == depois[campo]
    for pdm in ("500", "600"):
        assert grupo_de(segunda, pdm)["resumo"] == grupo_de(controle, pdm)["resumo"]
    with pytest.raises(acervo.AcumuloInvalido, match="Falta pedido"):
        gerar.tratar(carga(REGISTROS_DE_A, A), cadastro(), pedidos=de_cnpj(DISTRIBUIDORA[:8]))


@pytest.mark.parametrize("danificado", [None, "{", "{}", '{"versao":2,"raizes":[],"registros":[1]}',
                                         '{"versao":1,"raizes":[],"registros":[]}', '{"versao":1,"raizes":[],"registros":[true]}'])
def test_sem_historico_confiavel_nao_refaz_da_lista_recebida(historico_privado, so_a_com_retirada, danificado):
    anterior = coletar.carregar_base(so_a_com_retirada.anexos)
    if danificado is None:
        historico_privado.unlink()
    else:
        historico_privado.write_text(danificado, encoding="utf8")
    with pytest.raises(acervo.AcumuloInvalido, match="Restaure"):
        gerar.tratar(carga(REGISTROS_DE_B, B), cadastro(), anterior, de_registro(31))
    assert (historico_privado.read_text(encoding="utf8") if historico_privado.exists() else None) == danificado


def test_falha_na_geracao_nao_esquece_pedido(tmp_path, monkeypatch, historico_privado):
    def falhar(*args, **kwargs):
        raise RuntimeError("interrupção")
    monkeypatch.setattr(site, "gerar_site", falhar)
    saida = tmp_path / "site"
    with pytest.raises(RuntimeError, match="interrupção"):
        gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), saida, pedidos=de_registro(31))
    assert not saida.exists() and historico_privado.exists()
    with pytest.raises(acervo.AcumuloInvalido, match="Falta pedido"):
        gerar.entrada()


def test_falha_na_gravacao_preserva_historico(historico_privado, monkeypatch):
    retiradas.conferir(de_registro(31))
    original = historico_privado.read_bytes()

    def falhar(*args):
        raise OSError("falha de escrita")
    monkeypatch.setattr(Path, "replace", falhar)
    with pytest.raises(RetiradasInvalidas, match="guardar o histórico"):
        retiradas.conferir(de_registro(31, 32))
    assert historico_privado.read_bytes() == original
    assert not list(historico_privado.parent.glob("tmp*"))
