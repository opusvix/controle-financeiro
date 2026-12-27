# PyInstaller: gera um ControleFinanceiro.exe único, com janela nativa.
# Rode pelo scripts\gerar_exe.bat (ele prepara tudo antes). Executar da RAIZ do projeto.
import importlib.util

from PyInstaller.utils.hooks import collect_all, collect_submodules

# Recursos que precisam ir dentro do .exe: as telas compiladas e as migrações do banco.
datas = [
    ("frontend/dist", "frontend/dist"),      # abre em RAIZ(_MEIPASS)/frontend/dist
    ("backend/app/migrations", "app/migrations"),
]
binaries = []
hiddenimports = collect_submodules("uvicorn")

# A janela nativa (pywebview) e seus backends costumam escapar à análise automática.
# msoffcrypto-tool decifra a fatura .xlsx do C6 (protegida por senha): ele escolhe o
# parser do formato em tempo de execução, então os submódulos escapam à análise estática
# do PyInstaller e precisam ser coletados à mão, senão o .exe quebra ao abrir o .xlsx.
for pacote in ("webview", "msoffcrypto"):
    d, b, h = collect_all(pacote)
    datas += d
    binaries += b
    hiddenimports += h

# Leitura de cupom por FOTO (OCR). O pacote é OPCIONAL: só entra no .exe se estiver
# instalado neste venv (quem quer a leitura por foto roda scripts\ler_cupom_por_foto.bat
# antes de gerar). Sem isso, a análise do PyInstaller empacotava o código do rapidocr
# mas NÃO os dados dele (config.yaml + models\*.onnx), e no .exe RapidOCR() quebrava.
# collect_all traz esses arquivos de dados junto. Se o pacote não estiver instalado,
# pulamos — o .exe fica leve e a tela avisa como ligar o OCR.
for pacote in ("rapidocr_onnxruntime", "onnxruntime"):
    if importlib.util.find_spec(pacote) is not None:
        d, b, h = collect_all(pacote)
        datas += d
        binaries += b
        hiddenimports += h

# Leitura de cupom por IA (biblioteca oficial da Anthropic). Ela usa httpx, que por sua
# vez precisa do certifi (o pacote com os certificados do HTTPS): sem empacotar o
# cacert.pem a chamada HTTPS quebra no .exe. O jiter é um parser JSON compilado que
# escapa à análise estática. collect_all traz os dados/binários de cada um.
for pacote in ("anthropic", "httpx", "httpcore", "certifi", "jiter", "distro"):
    if importlib.util.find_spec(pacote) is not None:
        d, b, h = collect_all(pacote)
        datas += d
        binaries += b
        hiddenimports += h

a = Analysis(
    ["backend/run_desktop.py"],
    pathex=["backend"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    # NÃO excluir httpx: a leitura de cupom por IA (anthropic) depende dele. Excluí-lo aqui
    # cancela o collect_all acima e quebra a chamada HTTPS dentro do .exe.
    excludes=["pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ControleFinanceiro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,              # sem janela preta de terminal
    icon="scripts/icone.ico",
)

# Segundo executável, da MESMA base: abre em modo DEMONSTRAÇÃO.
# O modo é detectado pelo nome do arquivo (ver backend/run_desktop.py),
# por isso reaproveita o mesmo Analysis e PYZ — só muda o nome.
exe_demo = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ControleFinanceiro-Demonstracao",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon="scripts/icone.ico",
)
