"""Primeira versão: da pesquisa de preços do Compras.gov.br ao site estático.

- `precos.py`: contrato de dados, chave, unidade, valor atípico e unidade a conferir;
- `fornecedores.py`: cruzamento com o cadastro do CNPJ, mascaramento e lista de quem fornece;
- `exportar.py`: Parquet, JSON e CSV já mascarados, manifesto, conciliação e travas;
- `site.py`: páginas estáticas, montadas só a partir dos JSON já mascarados;
- `gerar.py`: a geração inteira a partir do cache local ou de uma coleta pronta, sem rede;
- `acervo.py`: o que uma versão guarda para a rodada seguinte e a junção das classes mantidas com a coleta nova;
- `coletar.py`: coleta retomável, com checkpoint por consulta, e anexos de versão com o acervo mascarado;
- `cnpj.py`: arquivos mensais do CNPJ e o índice que cruza qualquer coleta com eles;
- `publicar.py`: entradas do fluxo de publicação, conferidas antes de cada passo.

A ordem de uma carga nova é `coletar`, `cnpj baixar`, `cnpj atualizar-socios`, `gerar`, `preparar-release` e
`verificar-release`. Só os três primeiros usam a rede: `coletar` no Compras.gov.br, os dois de `cnpj.py` na Receita.
O fluxo de publicação roda essa mesma sequência.

As regras de documento, mascaramento, critério de julgamento, quartis e escape de texto são as de
`investigacao/`, importadas de lá. Este pacote não repete nenhuma delas.
"""
