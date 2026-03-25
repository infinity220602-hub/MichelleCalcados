# Sistema web — sistema.calcados.michelle

Esta versão adiciona uma camada web ao sistema existente sem remover o desktop em PySide6.

## Como rodar localmente

```bash
python -m pip install -r requirements.txt
python web_app.py
```

Acesso local:

- http://127.0.0.1:5000
- http://localhost:5000

## Como publicar para receber uma URL pública

Você precisa subir estes arquivos em uma hospedagem Python que aceite Flask/Gunicorn.

Exemplos comuns:
- Render
- Railway
- VPS Linux com Nginx + Gunicorn
- EasyPanel / Coolify em VPS

Com este projeto, o comando de inicialização é:

```bash
gunicorn wsgi:app --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120
```

## Nome do site

O nome visual da aplicação já está configurado como:

```text
sistema.calcados.michelle
```

Importante:

- `sistema.calcados.michelle` é o nome do sistema dentro do site.
- Para virar uma URL pública real, você precisa de um domínio ou subdomínio válido.
- Exemplos de URL pública real:
  - `https://sistema-calcados-michelle.onrender.com`
  - `https://sistema.seudominio.com.br`

## Banco de dados

O sistema continua usando SQLite.

Se você publicar em uma hospedagem sem disco persistente, o banco pode ser perdido após reinicialização ou novo deploy.
Para produção real, use uma das opções:

- volume persistente da hospedagem
- VPS com disco local
- futura migração para PostgreSQL

## Credenciais

As credenciais continuam sendo lidas pelo mesmo sistema já existente (`database.py` + arquivo de autenticação).

## Variáveis opcionais

- `WEB_SECRET_KEY` → chave da sessão Flask
- `PORT` → porta da aplicação
- `HOST` → host da aplicação

O arquivo `env.local` também é carregado automaticamente quando existir.
