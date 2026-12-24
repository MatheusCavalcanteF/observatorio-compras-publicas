"""Filial que vem sem razão social na compra enquanto outra filial da mesma empresa aparece com nome.

A falta do nome é daquele CNPJ, não da empresa: ele fica sem nome, a outra continua, e o que não pode sair é o CNPJ
completo da que ficou sem nome. Fornecedores fictícios. Sem rede.
"""
import re
import socket
from dataclasses import replace
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from investigacao import privacidade as p
from observatorio import coletar, fornecedores, precos, site
from observatorio.retiradas import Retiradas
from tests import ficticio
from tests.ficticio import DISTRIBUIDORA, INDUSTRIA, registro
from tests.test_observatorio_acervo import A, B, cadastro, carga, de_b, grupo_de, linhas_de, publicar, segredos_em, sem_nome

FILIAL = ficticio.cnpj("334445550002")  # a mesma empresa da distribuidora
COM_NOME = [registro(chave) for chave in (1, 2, 3)]
SEM_RAZAO = [registro(4, niFornecedor=FILIAL, nomeFornecedor=None), registro(5, niFornecedor=FILIAL, nomeFornecedor="  ")]
DA_INDUSTRIA = {"niFornecedor": INDUSTRIA, "nomeFornecedor": "INDUSTRIA EXEMPLO S/A"}


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def sem_razao_no_cadastro(mes: str = "2026-11") -> fornecedores.CadastroDoMes:
    return replace(cadastro(mes), ler_razoes_sociais=lambda _: {})


def onde_aparece(pasta: Path, documento: str) -> list[str]:
    """Os arquivos que trazem o CNPJ completo, com ou sem pontuação. Não usa a guarda."""
    achados = []
    for caminho in (a for a in pasta.rglob("*") if a.is_file()):
        texto = str(pq.ParquetFile(caminho).read().to_pylist()) if caminho.suffix == ".parquet" else caminho.read_text(encoding="utf-8")
        achados += [caminho.name] * (documento in texto or site.cnpj(documento) in texto)
    return achados


def quem(rodada) -> dict[int, tuple]:
    return {chave: (linha["fornecedor_classe"], linha["fornecedor_documento"]) for chave, linha in linhas_de(rodada.anexos).items()}


VISIVEL, OCULTA = (p.PESSOA_JURIDICA, DISTRIBUIDORA), (p.SEM_CONFIRMACAO, None)


# ---------- uma coleta só ----------

@pytest.mark.parametrize("do_mes", [cadastro(), sem_razao_no_cadastro()], ids=["cadastro-com-razao", "cadastro-sem-razao"])
def test_filial_sem_razao_social_fica_sem_nome_e_a_outra_continua(tmp_path, do_mes):
    rodada = publicar(tmp_path, carga(COM_NOME + SEM_RAZAO, A), do_mes)
    assert quem(rodada) == {1: VISIVEL, 2: VISIVEL, 3: VISIVEL, 4: OCULTA, 5: OCULTA}
    assert sem_nome(rodada, "500") == {p.SEM_CONFIRMACAO: (1, 2)}
    lista = grupo_de(rodada, "500")["quem_fornece"]
    assert [(f["documento"], f["precos"]) for f in lista["com_nome"]] == [(DISTRIBUIDORA, 3)] and lista["fornecedores"] == 2
    assert onde_aparece(tmp_path, FILIAL) == [] and onde_aparece(tmp_path, DISTRIBUIDORA)
    assert coletar.verificar_release(rodada.anexos)["registros"] == 5


@pytest.mark.parametrize("informado", [{"tipoPessoa": "PJ"}, {"naturezaJuridicaId": "2062"}, {"tipoPessoa": "PJ", "naturezaJuridicaId": "2062"}])
def test_tipo_de_pessoa_informado_na_compra_nao_muda_o_caso(tmp_path, informado):
    """A pesquisa de preços não traz esses campos; o módulo de contratações, sim."""
    rodada = publicar(tmp_path, carga([*COM_NOME, registro(4, niFornecedor=FILIAL, nomeFornecedor=None, **informado)], A), cadastro())
    assert (quem(rodada)[1], quem(rodada)[4]) == (VISIVEL, OCULTA)


def test_marca_da_filial_sem_nome_nao_entrega_a_empresa(tmp_path):
    """Na linha dela, uma palavra da razão social de qualquer filial basta para a marca sair. Nas da outra, a marca fica."""
    marcados = [registro(1, marca="Modelo"), registro(4, niFornecedor=FILIAL, nomeFornecedor=None, marca="Modelo"),
                registro(5, niFornecedor=FILIAL, nomeFornecedor=None, marca="OUTRA"),
                registro(6, **DA_INDUSTRIA, marca=f"CNPJ {FILIAL}")]
    rodada = publicar(tmp_path, carga(marcados, A), sem_razao_no_cadastro())
    assert {chave: linha["marca"] for chave, linha in linhas_de(rodada.anexos).items()} == {1: "Modelo", 4: None, 5: "OUTRA", 6: None}


def _guarda(registros: list[dict], do_mes=None, pedidos=Retiradas()) -> fornecedores.Guarda:
    return fornecedores.identificar(precos.juntar([registros])["registros"], do_mes or cadastro(), pedidos).guarda


def test_guarda_procura_o_cnpj_completo_da_filial_e_a_raiz_so_se_ninguem_a_mostra():
    com_a_outra, sozinha = _guarda(COM_NOME + SEM_RAZAO), _guarda(SEM_RAZAO)
    for guarda in (com_a_outra, sozinha, com_a_outra.com(), sozinha.com()):
        assert guarda.achado(FILIAL) == guarda.achado(f"CNPJ {site.cnpj(FILIAL)}") == "documento"
    for texto in (site.cnpj(DISTRIBUIDORA), "raiz 33.444.555", "DISTRIBUIDORA MODELO LTDA"):
        assert com_a_outra.achado(texto) is None and com_a_outra.com().achado(texto) is None
        assert sozinha.achado(texto) and sozinha.com().achado(texto)
        assert sozinha.com(nomes_exibidos=["DISTRIBUIDORA MODELO LTDA"], raizes_exibidas=["33444555"]).achado(texto) is None


def test_sinal_de_uma_pessoa_continua_valendo_para_a_empresa_inteira(tmp_path):
    """Uma terceira filial com nome de pessoa: nenhuma aparece, e a raiz e os nomes são segredo."""
    terceira = registro(6, niFornecedor=ficticio.cnpj("334445550003"), nomeFornecedor=f"33.444.555 {ficticio.NOMES_SECRETOS['filial']}")
    registros = [*COM_NOME, *SEM_RAZAO, terceira, registro(7, **DA_INDUSTRIA)]
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert {classe for chave, (classe, _) in quem(rodada).items() if chave != 7} == {p.MEI}
    assert segredos_em(tmp_path, ("DISTRIBUIDORA", "VELADA", DISTRIBUIDORA, FILIAL)) == []
    assert _guarda(registros).com(raizes_exibidas=["33444555"]).achado("raiz 33.444.555") == "raiz de CNPJ"


def test_sem_o_cadastro_ninguem_da_empresa_aparece(tmp_path):
    publicar(tmp_path, carga(COM_NOME + SEM_RAZAO, A), fornecedores.SEM_CADASTRO)
    assert segredos_em(tmp_path, ("DISTRIBUIDORA", DISTRIBUIDORA, FILIAL)) == []


# ---------- com uma versão anterior ----------

NOVA_SEM_RAZAO = [de_b(201, niFornecedor=FILIAL, nomeFornecedor=None), de_b(202, **DA_INDUSTRIA)]


@pytest.mark.parametrize("novos", [NOVA_SEM_RAZAO, [*NOVA_SEM_RAZAO, de_b(203)]], ids=["so-a-sem-nome", "as-duas"])
@pytest.mark.parametrize("do_mes", [cadastro("2026-12"), sem_razao_no_cadastro("2026-12")], ids=["cadastro-com-razao", "cadastro-sem-razao"])
def test_filial_sem_nome_na_coleta_nova_nao_tira_o_nome_da_outra_na_mantida(tmp_path, novos, do_mes):
    base = publicar(tmp_path / "1", carga(COM_NOME, A), cadastro())
    segunda = publicar(tmp_path / "2", carga(novos, B), do_mes, base.anexos)
    assert {chave: quem(segunda)[chave] for chave in (1, 2, 3, 201)} == {1: VISIVEL, 2: VISIVEL, 3: VISIVEL, 201: OCULTA}
    assert onde_aparece(tmp_path / "2", FILIAL) == []
    # É o que sai quando tudo é coletado de uma vez.
    direta = publicar(tmp_path / "d", carga(COM_NOME + novos, A, B), do_mes)
    assert linhas_de(segunda.anexos) == linhas_de(direta.anexos)
    for pdm in ("500", "600"):
        assert grupo_de(segunda, pdm)["quem_fornece"] == grupo_de(direta, pdm)["quem_fornece"]


def test_filial_que_tinha_nome_e_agora_vem_sem_perde_o_nome_so_ela(tmp_path):
    """O mesmo CNPJ não pode ser segredo na coleta nova e aparecer na classe mantida."""
    base = publicar(tmp_path / "1", carga([*COM_NOME, registro(4, niFornecedor=FILIAL)], A), cadastro())
    assert onde_aparece(base.site, FILIAL)
    segunda = publicar(tmp_path / "2", carga(NOVA_SEM_RAZAO, B), cadastro("2026-12"), base.anexos)
    assert {chave: quem(segunda)[chave] for chave in (1, 2, 3, 4)} == {1: VISIVEL, 2: VISIVEL, 3: VISIVEL, 4: OCULTA}
    assert sem_nome(segunda, "500") == {p.SEM_CONFIRMACAO: (1, 1)} and onde_aparece(tmp_path / "2", FILIAL) == []
    assert segunda.medidas["versao_anterior"]["perderam_o_nome"] == {"fornecedores": 1, "registros": 1, "marcas": 0}


def test_versao_com_a_filial_sem_nome_serve_de_base(tmp_path):
    base = publicar(tmp_path / "1", carga(COM_NOME + SEM_RAZAO, A), cadastro())
    segunda = publicar(tmp_path / "2", carga([de_b(201), *NOVA_SEM_RAZAO[1:]], B), cadastro("2026-12"), base.anexos)
    assert {chave: quem(segunda)[chave] for chave in (1, 4, 5, 201)} == {1: VISIVEL, 4: OCULTA, 5: OCULTA, 201: VISIVEL}
    assert sem_nome(segunda, "500") == {p.SEM_CONFIRMACAO: (1, 2)}


def test_empresa_que_virou_de_um_socio_so_some_inteira_mesmo_com_a_filial_sem_nome(tmp_path):
    base = publicar(tmp_path / "1", carga(COM_NOME, A), cadastro())
    segunda = publicar(tmp_path / "2", carga(NOVA_SEM_RAZAO, B), cadastro("2026-12", _33444555=[1, "2"]), base.anexos)
    assert {quem(segunda)[chave] for chave in (1, 2, 3, 201)} == {(p.UMA_PESSOA, None)}
    assert segredos_em(tmp_path / "2", ("DISTRIBUIDORA", DISTRIBUIDORA, FILIAL)) == []


# ---------- com pedidos de retirada ----------

@pytest.mark.parametrize("com_base", [False, True])
def test_pedido_da_empresa_tira_todas_as_filiais(tmp_path, com_base):
    pedidos = Retiradas(raizes=frozenset({"33444555"}), pedidos=1)
    if com_base:
        base = publicar(tmp_path / "1", carga(COM_NOME, A), cadastro())
        rodada = publicar(tmp_path / "2", carga(NOVA_SEM_RAZAO, B), cadastro("2026-12"), base.anexos, pedidos)
    else:
        rodada = publicar(tmp_path / "2", carga([*COM_NOME, *SEM_RAZAO, registro(6, **DA_INDUSTRIA)], A), cadastro(), pedidos=pedidos)
    assert {classe for classe, documento in quem(rodada).values() if documento is None} == {p.SEM_CONFIRMACAO}
    assert segredos_em(tmp_path / "2", ("DISTRIBUIDORA", DISTRIBUIDORA, FILIAL)) == []  # nem a raiz pontuada


@pytest.mark.parametrize("com_base", [False, True])
def test_pedido_por_registro_que_deixa_so_a_filial_sem_nome(tmp_path, com_base):
    """O registro retirado era o único com a razão social da filial, e a outra filial continua com nome."""
    pedidos = Retiradas(registros=frozenset({4}), pedidos=1)
    da_filial = [registro(4, niFornecedor=FILIAL, nomeFornecedor="ZIRCONIA NOME LTDA"), registro(5, niFornecedor=FILIAL, nomeFornecedor="")]
    if com_base:
        base = publicar(tmp_path / "1", carga([de_b(201)], B), cadastro())
        rodada = publicar(tmp_path / "2", carga(da_filial, A), sem_razao_no_cadastro("2026-12"), base.anexos, pedidos)
    else:
        rodada = publicar(tmp_path / "2", carga(COM_NOME + da_filial, A), sem_razao_no_cadastro(), pedidos=pedidos)
    assert (quem(rodada)[4], quem(rodada)[5], quem(rodada)[201 if com_base else 1]) == (OCULTA, OCULTA, VISIVEL)
    assert onde_aparece(tmp_path / "2", FILIAL) == [] and segredos_em(tmp_path / "2", ("ZIRCONIA",)) == []


def test_pedido_da_empresa_em_que_so_a_filial_sem_nome_aparece(tmp_path):
    """A razão social vem só do cadastro, e basta uma palavra dela para a marca sair da linha."""
    registros = [registro(4, niFornecedor=FILIAL, nomeFornecedor=None, marca="Modelo"), registro(6, **DA_INDUSTRIA, marca="Distribuidora Modelo Ltda")]
    rodada = publicar(tmp_path, carga(registros, A), cadastro(), pedidos=Retiradas(raizes=frozenset({"33444555"}), pedidos=1))
    assert {chave: linha["marca"] for chave, linha in linhas_de(rodada.anexos).items()} == {4: None, 6: None}


def test_pedido_por_registro_da_unica_linha_com_nome_deixa_a_raiz_em_segredo(tmp_path):
    registros = [registro(1), *SEM_RAZAO, registro(6, **DA_INDUSTRIA)]
    rodada = publicar(tmp_path, carga(registros, A), cadastro(), pedidos=Retiradas(registros=frozenset({1}), pedidos=1))
    assert {quem(rodada)[chave] for chave in (1, 4, 5)} == {OCULTA}
    assert segredos_em(tmp_path, ("DISTRIBUIDORA", DISTRIBUIDORA, FILIAL)) == []


@pytest.mark.parametrize("de_onde", ["registro-retirado", "classe-mantida"])
def test_nome_que_era_so_da_filial_continua_segredo_com_a_outra_na_pagina(tmp_path, de_onde):
    """O nome da empresa é público pela outra filial. O que só esta usava, não."""
    marcas = [registro(6, **DA_INDUSTRIA, marca="Zirconia Nome Ltda"), registro(7, **DA_INDUSTRIA, marca="Distribuidora Modelo Ltda")]
    da_filial = registro(4, niFornecedor=FILIAL, nomeFornecedor="ZIRCONIA NOME LTDA")
    if de_onde == "registro-retirado":
        registros = [*COM_NOME, da_filial, registro(5, niFornecedor=FILIAL, nomeFornecedor=""), *marcas]
        rodada = publicar(tmp_path / "2", carga(registros, A), sem_razao_no_cadastro(), pedidos=Retiradas(registros=frozenset({4}), pedidos=1))
    else:
        base = publicar(tmp_path / "1", carga([*COM_NOME, da_filial, *marcas], A), cadastro())
        assert onde_aparece(base.site, FILIAL)
        rodada = publicar(tmp_path / "2", carga(NOVA_SEM_RAZAO, B), cadastro("2026-12"), base.anexos)
    linhas = linhas_de(rodada.anexos)
    assert (linhas[4]["fornecedor_nome"], linhas[6]["marca"]) == (None, None)
    # Se a coleta nova só traz a filial sem nome, ela não sabe que a razão social é pública pela classe mantida, e omite.
    assert linhas[7]["marca"] == ("Distribuidora Modelo Ltda" if de_onde == "registro-retirado" else None)
    assert linhas[1]["fornecedor_nome"] == "DISTRIBUIDORA MODELO LTDA"
    assert segredos_em(tmp_path / "2", ("ZIRCONIA",)) == [] and onde_aparece(tmp_path / "2", FILIAL) == []


def test_mensagens_nao_citam_a_filial(tmp_path, monkeypatch):
    """Se a regra falhasse e o CNPJ dela saísse, a geração pararia sem dizer qual."""
    from observatorio import exportar
    original = site.pagina_dos_materiais
    monkeypatch.setattr(site, "pagina_dos_materiais", lambda indice: original(indice).replace("</h1>", f" {site.cnpj(FILIAL)}</h1>"))
    with pytest.raises(exportar.DadoPessoalNaSaida, match="materiais.html") as erro:
        publicar(tmp_path, carga(COM_NOME + SEM_RAZAO, A), cadastro())
    assert not re.search("33.?444.?555", str(erro.value))
