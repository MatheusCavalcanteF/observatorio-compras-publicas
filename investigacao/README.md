# Investigação

Scripts de medição sobre as fontes de dados de compras públicas. Cada número citado
em `docs/plano.md` aponta para o script daqui que o gerou e para o tamanho da amostra.

Regras desta pasta:

- Todo sorteio usa semente fixa, para que a medição possa ser repetida.
- As respostas brutas ficam em `dados/cache/`, fora do Git. Rodar de novo lê o cache
  e não consulta a fonte outra vez.
- Cada fonte tem um teto de requisições para a etapa inteira, intervalo de 1 segundo
  entre chamadas e parada na terceira resposta 429 ou 403 seguida.
