# AutoCutPoster

Projeto combinado com duas partes:

- `TiktokAutoUploader/`: painel Flask para contas, projetos, downloads, fila e upload
- `youtube-heatmap-clipper/`: engine de corte e geração de clipes

## Estrutura

O `dashboard.py` dentro de `TiktokAutoUploader/` importa o `run.py` do `youtube-heatmap-clipper/`, então as duas pastas precisam ficar lado a lado.

## Como iniciar

```bash
cd TiktokAutoUploader
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python dashboard.py
```

Abra:

```text
http://127.0.0.1:5000
```

## Observacoes

- `ffmpeg` precisa estar instalado no sistema
- cookies, videos gerados, estado local e `.env` ficam fora do versionamento
- o projeto usa o navegador normal da maquina para capturar sessao do TikTok
