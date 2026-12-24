"""Gera a primeira versão inteira a partir do que já está em disco. Não usa a rede.

Lê os registros da pesquisa de preços que as medições 5 e 6 deixaram em `dados/cache/` e o cadastro do
CNPJ em `dados/cnpj/`. Um registro que falte no cache interrompe a geração em vez de ir buscar na fonte.
Com --coleta, os registros vêm de uma pasta de `coletar.py` já terminada. Com --cnpj, o cadastro vem de uma
pasta mensal preparada por `cnpj.py`, que cobre qualquer coleta; fornecedor fora do índice dela interrompe a
geração. Com --sem-cadastro, o cadastro não é lido e nenhum fornecedor sai com nome: é a saída para quando
os arquivos do CNPJ não estão disponíveis.

O site é montado numa pasta temporária ao lado da saída. Só depois de a conciliação fechar, de a
varredura não achar dado de fornecedor mascarado e de o tamanho caber no teto ele toma o lugar da
versão anterior. Se algo falha, a versão anterior continua como estava.

As medidas da geração vão para um arquivo fora da pasta do site, só com contagens.

Rodar: python -m observatorio.gerar [--saida build/fase1] [--teto-mb 800] [--coleta pasta] [--cnpj pasta | --sem-cadastro]
Ver:   python -m http.server 8000 --directory build/fase1
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from observatorio import coletar, exportar, fornecedores, precos, site

SAIDA = Path(__file__).resolve().parent.parent / "build" / "fase1"


class SaidaOcupada(RuntimeError):
    """A pasta de saída tem algo que este programa não gerou."""


def carga_do_cache() -> exportar.Carga:
    """Os registros das medições 5 e 6, com os totais que a fonte informou para cada consulta."""
    medicao = m16.medicao_sem_rede()
    lotes = [lote for _, lote in m16.ler_lotes(medicao)]
    if medicao.da_rede:
        raise RuntimeError("A leitura usou a rede")
    m05 = json.loads(m16.M05.read_text(encoding="utf-8"))
    m06 = json.loads(m16.M06.read_text(encoding="utf-8"))
    por_pdm = {str(pdm["pdm"]): pdm["registros"] for pdm in m06["pdms"] if pdm["status"] == 200}
    por_pdm.update({str(pdm["pdm"]): pdm["total_de_registros"] for pdm in m05["materiais_variados_por_pdm"] if pdm.get("pdm")})
    por_codigo = {codigo["codigo"]: codigo["total_de_registros"]
                  for codigo in m05["codigos_da_prova"] + m05["codigos_sorteados"]["codigos"]}
    return exportar.Carga(lotes=lotes, coleta_inicio=medicao.primeira, coleta_fim=medicao.ultima,
                          totais_por_pdm=por_pdm, totais_por_codigo=por_codigo)


def entrada(coleta: Path | None = None, sem_cadastro: bool = False,
            cnpj: Path | None = None) -> tuple[exportar.Carga, fornecedores.CadastroDoMes]:
    """A carga e o cadastro de uma geração.

    A carga vem do cache da investigação ou de uma pasta de coleta. O cadastro vem dos intermediários da
    investigação, de uma pasta mensal de `cnpj.py` ou de lugar nenhum, com todos mascarados.
    """
    if cnpj and sem_cadastro:
        raise coletar.PedidoInvalido("--cnpj e --sem-cadastro não podem ser usados juntos: um pede o cruzamento, o outro o dispensa")
    carga = coletar.carregar_carga(coleta) if coleta else carga_do_cache()
    if sem_cadastro:
        return carga, fornecedores.SEM_CADASTRO
    registros = precos.juntar(carga.lotes)["registros"]
    return carga, fornecedores.cadastro_do_mes(cnpj, registros, coleta) if cnpj else fornecedores.cadastro_local(registros)


def medir(tratados: exportar.Tratados, conciliacao: dict, pasta: Path, paginas: int, varridos: int, teto: int) -> dict:
    """Contagens da geração. Nada aqui identifica fornecedor."""
    linhas, publicos = tratados.linhas, tratados.fornecedores.publicos
    atipicos = [linha for linha in linhas if linha["valor_atipico"]]
    conferir = [linha for linha in linhas if linha["unidade_a_conferir"]]
    arquivos = [caminho for caminho in pasta.rglob("*") if caminho.is_file()]
    maior = max(arquivos, key=lambda caminho: (caminho.stat().st_size, caminho.name))
    return {
        "coleta_inicio": tratados.carga.coleta_inicio, "coleta_fim": tratados.carga.coleta_fim,
        "cadastro_do_cnpj": tratados.cadastro,
        "pdms": len({linha["pdm"] for linha in linhas}), "codigos": len({linha["codigo"] for linha in linhas}),
        "classes": len({linha["classe"] for linha in linhas}), "grupos_de_codigo_e_unidade": len(precos.por_grupo(linhas)),
        "registros": len(linhas), "precos_nas_estatisticas": sum(1 for linha in linhas if precos.comparavel(linha)),
        "precos_avaliados_pelas_regras": sum(1 for linha in linhas if linha["valor_atipico"] is not None),
        "valores_atipicos": len(atipicos), "unidade_a_conferir": len(conferir),
        "unidade_a_conferir_por_motivo": dict(sorted(Counter(linha["motivo_da_unidade"] for linha in conferir).items())),
        "unidade_a_conferir_e_valor_atipico": sum(1 for linha in conferir if linha["valor_atipico"]),
        "marcas_omitidas": sum(1 for linha in linhas if linha["marca_omitida"]),
        "fornecedores": len(publicos), "fornecedores_por_classe": dict(sorted(Counter(f["classe"] for f in publicos).items())),
        "registros_por_classe_de_fornecedor": dict(sorted(Counter(linha["fornecedor_classe"] for linha in linhas).items())),
        "conciliacao": {chave: valor for chave, valor in conciliacao.items() if chave != "por_pdm"},
        "pdms_conciliados": sum(1 for linha in conciliacao["por_pdm"] if linha["fechou"]),
        "paginas_html": paginas, "arquivos_varridos": varridos, "por_formato": exportar.tamanho_por_formato(pasta),
        "maior_arquivo": {"arquivo": maior.relative_to(pasta).as_posix(), "bytes": maior.stat().st_size},
        "bytes_do_site": exportar.conferir_tamanho(pasta, teto), "teto_em_bytes": teto}


def _pode_substituir(saida: Path) -> bool:
    """A pasta não existe, está vazia ou é uma geração anterior deste programa."""
    return not saida.exists() or (saida.is_dir() and (not any(saida.iterdir()) or (saida / "dados" / "manifesto.json").is_file()))


def _trocar(nova: Path, saida: Path) -> None:
    """Põe a pasta nova no lugar da anterior. Se a troca falha, a anterior volta."""
    if not saida.exists():
        nova.replace(saida)
        return
    anterior = saida.with_name(f"{saida.name}.anterior-{os.getpid()}")
    saida.replace(anterior)
    try:
        nova.replace(saida)
    except OSError:
        anterior.replace(saida)
        raise
    shutil.rmtree(anterior)


def gerar(carga: exportar.Carga, cadastro: fornecedores.CadastroDoMes, saida: Path, teto: int = exportar.TETO_DO_SITE,
          canal: str | None = None, canal_retirada: str | None = None) -> dict:
    """Trata, exporta, monta as páginas, confere e só então troca a pasta de saída. Devolve as medidas."""
    if not _pode_substituir(saida):
        raise SaidaOcupada(f"{saida} tem arquivos que não são de uma geração anterior; escolha outra pasta")
    canal = site.canal_valido(canal)
    canal_retirada = site.canal_valido(canal_retirada)
    tratados = exportar.tratar(carga, cadastro)
    nova = saida.with_name(f"{saida.name}.nova-{os.getpid()}")
    nova.mkdir(parents=True)
    try:
        conciliacao = exportar.gravar_dados(tratados, nova)
        paginas = site.gerar_site(nova, canal) if canal_retirada is None else site.gerar_site(nova, canal, canal_retirada)
        varridos = exportar.varrer(nova, tratados.fornecedores.guarda)
        medidas = medir(tratados, conciliacao, nova, paginas, varridos, teto)
        _trocar(nova, saida)
    finally:
        shutil.rmtree(nova, ignore_errors=True)
    return medidas


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m observatorio.gerar", description=__doc__.splitlines()[0])
    leitor.add_argument("--saida", type=Path, default=SAIDA, help="pasta do site (padrão: build/fase1)")
    leitor.add_argument("--teto-mb", type=float, default=exportar.TETO_DO_SITE / 1e6, help="tamanho máximo do site, em MB")
    leitor.add_argument("--canal", help="endereço https para reportar erro (ex.: issues do repositório); sem ele, a página avisa que falta")
    leitor.add_argument("--canal-retirada", help="endereço https de formulário privado para pedir retirada de dado")
    leitor.add_argument("--coleta", type=Path, help="pasta de uma coleta terminada; sem ela, o cache das medições 5 e 6")
    leitor.add_argument("--cnpj", type=Path, help="pasta mensal preparada por observatorio.cnpj; sem ela, a da investigação")
    leitor.add_argument("--sem-cadastro", action="store_true", help="não lê o cadastro do CNPJ e mascara todos os fornecedores")
    opcoes = leitor.parse_args(argumentos)
    try:
        carga, cadastro = entrada(opcoes.coleta, opcoes.sem_cadastro, opcoes.cnpj)
    except coletar.PedidoInvalido as erro:
        leitor.error(str(erro))
    saida = opcoes.saida.resolve()
    medidas = gerar(carga, cadastro, saida, int(opcoes.teto_mb * 1e6), opcoes.canal, opcoes.canal_retirada)
    texto = json.dumps(medidas, ensure_ascii=False, indent=1)
    saida.with_name(saida.name + "-medidas.json").write_text(texto + "\n", encoding="utf-8", newline="\n")
    print(texto)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
