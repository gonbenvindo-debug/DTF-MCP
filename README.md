# DTF MCP

Prepara arte para impressão *direct-to-film* (DTF) no teu computador. O comando `/halftone` usa **12 LPI a 300 dpi** por defeito. Guarda um PNG e volta a abri-lo para confirmar que cada píxel tem alfa 0 ou 255.

## Começar

Com [uv](https://docs.astral.sh/uv/getting-started/installation/) e Git instalados, adiciona esta entrada à configuração de servidores MCP do teu cliente e recarrega a ligação.

```json
{
  "mcpServers": {
    "dtf": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/gonbenvindo-debug/DTF-MCP@v0.2.0", "dtf-mcp"]
    }
  }
}
```

Escolhe **halftone** no menu de comandos e indica o caminho absoluto da imagem. O servidor disponibiliza um prompt e uma ferramenta com o nome `halftone`. O cliente pode mostrar o prompt como `/halftone` ou incluir o nome do servidor. Também podes pedir em linguagem natural:

> Usa halftone no ficheiro `C:\Arte\raio.png` para estampar em tecido preto com 12 cm de largura.

Com uma imagem anexada, escreve `/halftone` para usar o perfil de produção. Podes indicar a largura final e a lineatura, por exemplo `/halftone tecido branco, 10 cm, 20 LPI` ou `/halftone usa 60 LPI`.

Recebes o caminho de `raio-halftone.png`, as dimensões e a contagem de píxeis transparentes, opacos e semitransparentes. Uma nova execução cria `raio-halftone-2.png` se o primeiro ficheiro já existir.

## Ajustes da ferramenta

| Argumento | Predefinição | Utilização |
| --- | --- | --- |
| `image_path` | Obrigatório | Caminho absoluto de um PNG ou JPEG acessível ao servidor. |
| `background` | `auto` | Usa a transparência existente. Numa imagem opaca, reconhece fundos uniformes ou um fundo escuro com variações de luz nas margens. Se a leitura for ambígua, pede uma escolha explícita. |
| `width_cm` | Largura física da imagem | Largura final de toda a tela. Usa a resolução do original quando disponível e assume 300 ppp quando ausente. |
| `lpi` | `12` | Lineatura nominal em linhas por polegada. A 300 dpi podes escolher de 12 a 212 LPI. |
| `profile` | `auto` | Seleciona `production` entre 12 e 20 LPI e `classic` para lineaturas superiores. Também podes escolher explicitamente o perfil. |
| `dpi` | `300` | Resolução de saída, entre 150 e 1200 dpi. Alterar este valor conserva a largura física e a lineatura pedidas. |

Para um logo sobre fundo preto, usa `black` e avalia o PNG sobre preto. A ferramenta considera o preto de toda a imagem como cor do tecido e ajusta a cor dos pontos para reproduzir o degradé à distância. O modo `white` faz o equivalente sobre branco. Para preservar detalhes opacos pretos e brancos de uma arte já recortada, escolhe `alpha`. Este modo aplica a retícula apenas à transparência.

Em imagens com um fundo escuro irregular para tecido preto, as sombras profundas dão lugar ao tecido e a retícula desvanece nas extremidades. Este tratamento usa a luminosidade das margens e conserva as cores intensas do motivo.

No perfil de produção, as zonas claras usam menos pontos inteiros. A 300 dpi, os pontos isolados da grelha têm 11 píxeis de largura a 12 LPI (0,93 mm) e 7 a 20 LPI (0,59 mm). Em arte sobre tecido, o perfil reserva espaço em volta das zonas de tinta sólida. O perfil clássico usa uma retícula a 45° e pode produzir pontos e intervalos de 1–2 píxeis.

Define a largura antes da conversão e imprime a 100%. Confirma o registo da base branca e a transferência no tecido com uma prova. Redimensionar o PNG com interpolação pode voltar a criar píxeis semitransparentes. O limite é de 48 megapíxeis por imagem de entrada e saída.

## Desenvolvimento

Requer Python 3.11 ou superior. A partir de um ambiente virtual no repositório, executa:

```sh
python -m pip install -e .
python -m unittest
```

O executável `dtf-mcp` inicia o servidor por *stdio*. [Licença MIT](LICENSE).
