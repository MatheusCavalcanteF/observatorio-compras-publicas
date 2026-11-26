# Observatório de Compras Públicas

Nome provisório. Projeto em fase de investigação: ainda não há site publicado.

A ideia é reunir compras públicas brasileiras de todas as categorias e esferas e
responder a duas perguntas sobre cada item comprado: esse preço faz sentido perto do
que outros órgãos pagaram, e quem forneceu.

## O que existe hoje

- `docs/plano.md`: o que as fontes entregam, a arquitetura, o escopo da primeira versão,
  os riscos e as fases.
- `investigacao/`: os scripts que geraram cada número do plano, com semente fixa, e os
  resultados em `investigacao/resultados/`.
- `tests/`: testes sem rede do cliente de coleta, do sorteio, do mascaramento de
  fornecedor, do escape de texto, do resumo de preços e da página de prova.

## O que a investigação encontrou

Medições de 13 de novembro de 2026, detalhadas no plano:

- O Compras.gov.br tinha de 16% a 25% das contratações que o PNCP recebeu em três dias
  sorteados. Das contratações municipais de uma amostra de 1.959, 8% vieram dele.
- No módulo de contratações do Compras.gov.br, os itens incluídos depois de 17 de abril de
  2026 não trazem código de catálogo. Antes disso, 79% traziam (amostra de 18.477 itens).
- Para o milho verde em conserva comprado por quilograma, a mediana é R$ 16,82 e metade dos
  preços fica entre R$ 13,84 e R$ 20,26, em 1.580 registros com critério de julgamento
  confirmado como preço unitário. Nesse grupo, o menor preço é R$ 0,01 e o maior, R$ 166,67.
- O código do critério de julgamento na pesquisa de preços mistura dois sistemas, e o
  percentual de desconto não basta para separar o maior desconto. Só entra nas estatísticas o
  critério confirmado como preço unitário; um valor desconhecido interrompe a coleta.
- A fonte publica o CPF de fornecedores pessoa física. O projeto mascara pessoa física e
  empresário individual antes de gerar qualquer arquivo publicável.

## Como rodar

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pytest -q
```

As medições estão descritas em `investigacao/README.md`.
