"""Peças comuns aos scripts de medição: endereços das fontes e gravação dos resultados."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from investigacao.amostra import SEMENTE
from investigacao.coleta import Coletor, Resposta

PASTA_RESULTADOS = Path(__file__).with_name("resultados")
PASTA_DADOS = Path(__file__).resolve().parent.parent / "dados"

COMPRAS = "https://dadosabertos.compras.gov.br"
ITENS = COMPRAS + "/modulo-contratacoes/2_consultarItensContratacoes_PNCP_14133"
RESULTADOS = COMPRAS + "/modulo-contratacoes/3_consultarResultadoItensContratacoes_PNCP_14133"
CONTRATACOES = COMPRAS + "/modulo-contratacoes/1_consultarContratacoes_PNCP_14133"
PRECO_MATERIAL = COMPRAS + "/modulo-pesquisa-preco/1_consultarMaterial"
UASG = COMPRAS + "/modulo-uasg/1_consultarUasg"
ORGAO = COMPRAS + "/modulo-uasg/2_consultarOrgao"
PDM = COMPRAS + "/modulo-material/3_consultarPdmMaterial"
PNCP_CONSULTA = "https://pncp.gov.br/api/consulta/v1"
PNCP_API = "https://pncp.gov.br/api/pncp/v1"


def em_pasta_versionada(caminho: Path) -> bool:
    """Se o caminho cai no projeto fora de `dados/`, que não vai para o Git, ou em qualquer outro repositório.

    O projeto conta mesmo sem a pasta `.git`: uma cópia baixada em zip pode virar repositório depois.
    """
    caminho, dados = Path(caminho).resolve(), PASTA_DADOS.resolve()
    if caminho.is_relative_to(dados):
        return False
    return caminho.is_relative_to(dados.parent) or any((pasta / ".git").exists() for pasta in (caminho, *caminho.parents))


class Medicao:
    """Acompanha as respostas usadas por um script, para registrar de quando são os dados."""

    def __init__(self, coletor: Coletor | None = None):
        self.coletor = coletor or Coletor()
        self.respostas = 0
        self.da_rede = 0
        self.primeira = None
        self.ultima = None

    def obter(self, base: str, parametros: dict | None = None, **pedido) -> Resposta:
        """`pedido` vai direto ao coletor: método, cabeçalhos e corpo de um PROPFIND."""
        resposta = self.coletor.obter(base, parametros, **pedido)
        self.respostas += 1
        self.da_rede += 0 if resposta.do_cache else 1
        self.primeira = min(filter(None, [self.primeira, resposta.coletado_em]))
        self.ultima = max(filter(None, [self.ultima, resposta.coletado_em]))
        return resposta

    def json(self, base: str, parametros: dict | None = None):
        """Corpo JSON de uma resposta 200; qualquer outro status interrompe a medição."""
        resposta = self.obter(base, parametros)
        if resposta.status != 200:
            raise RuntimeError(f"Resposta {resposta.status} em {resposta.url}")
        return resposta.json()

    def contar(self, base: str, parametros: dict) -> int:
        """Total de registros de uma consulta, lido da primeira página com o menor tamanho aceito."""
        return int(self.json(base, {**parametros, "pagina": 1, "tamanhoPagina": 10})["totalRegistros"])

    def resumo(self) -> dict:
        return {"respostas_usadas": self.respostas, "coleta_inicio": self.primeira, "coleta_fim": self.ultima}


def gravar(nome: str, script: str, medicao: Medicao, conteudo: dict) -> Path:
    """Grava o resultado de uma medição em JSON estável, com a origem e a data da coleta."""
    PASTA_RESULTADOS.mkdir(exist_ok=True)
    caminho = PASTA_RESULTADOS / f"{nome}.json"
    saida = {"script": script, "semente": SEMENTE, **medicao.resumo(), **conteudo}
    caminho.write_text(json.dumps(saida, ensure_ascii=False, indent=1, sort_keys=False) + "\n",
                       encoding="utf-8", newline="\n")
    print(f"investigacao/resultados/{caminho.name}: {medicao.respostas} respostas, {medicao.da_rede} da rede",
          file=sys.stderr)
    return caminho


def proporcao(parte: int, total: int) -> float | None:
    return round(parte / total, 4) if total else None


def baixar_pdms(m: Medicao) -> list[dict]:
    """Lista inteira de padrões descritivos de material (PDM) do catálogo, com grupo e classe."""
    registros, pagina = [], 1
    while True:
        corpo = m.json(PDM, {"pagina": pagina, "tamanhoPagina": 500})
        registros += corpo["resultado"]
        if pagina >= corpo["totalPaginas"]:
            return registros
        pagina += 1
