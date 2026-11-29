# Guía de instalación de jota-cripto (desde cero)

El bot es un solo archivo de Python (`cripto.py`) que no usa librerías externas.
Funciona en Windows, Mac, Linux y en el celular (Termux). Solo necesita Python 3.8+
e internet. **Solo analiza: no coloca órdenes.**

---

## WINDOWS (desde cero: sin Python y sin carpeta)

### Paso 1 — Instalar Python (solo la primera vez en ese computador)
1. Abre **PowerShell** (botón Inicio, escribe `powershell`, Enter).
2. Instala Python:

       winget install Python.Python.3.12

3. **Cierra PowerShell y ábrelo de nuevo** (importante).
4. Comprueba que quedó:

       python --version

   Debe decir algo como `Python 3.12.x`.
   - Si no funciona `python`, prueba `py --version`. Si ese sí sirve, usa `py`
     en lugar de `python` en todos los comandos de abajo.

### Paso 2 — Crear la carpeta del bot y entrar en ella

       mkdir "$HOME\Documents\jota-cripto"
       cd "$HOME\Documents\jota-cripto"

### Paso 3 — Descargar el bot dentro de la carpeta

       curl.exe -L -o cripto.py https://raw.githubusercontent.com/Jonhota77/jota-cripto/main/cripto.py

   Comprueba que llegó:

       dir

   Debe aparecer `cripto.py`.

### Paso 4 — Configurar (una sola vez)

       python cripto.py config --set intervalo=1d stop_atr=2 objetivo_r=3

### Paso 5 — Correr el backtest (obligatorio una vez por computador)
Sin esto, el escáner no marca COMPRA.

       python cripto.py backtest --setup ruptura --intervalos 4h,1d --stop-atrs 1.5,2,2.5 --rs 2,3,4

### Paso 6 — Usarlo

       python cripto.py scan --senales                      # cripto
       python cripto.py scan --mercado acciones --senales   # acciones EE. UU.

---

## CELULAR (Android, con Termux)

1. Instala **Termux** desde F-Droid (no desde Play Store).
2. En Termux:

       pkg install python curl
       curl -L -o ~/cripto.py https://raw.githubusercontent.com/Jonhota77/jota-cripto/main/cripto.py
       cd ~
       python cripto.py config --set intervalo=1d stop_atr=2 objetivo_r=3
       python cripto.py backtest --setup ruptura --intervalos 4h,1d --stop-atrs 1.5,2,2.5 --rs 2,3,4
       python cripto.py scan --senales

---

## MAC / LINUX

Python casi siempre ya viene. En la Terminal:

       mkdir ~/jota-cripto && cd ~/jota-cripto
       curl -L -o cripto.py https://raw.githubusercontent.com/Jonhota77/jota-cripto/main/cripto.py
       python3 cripto.py config --set intervalo=1d stop_atr=2 objetivo_r=3
       python3 cripto.py backtest --setup ruptura --intervalos 4h,1d --stop-atrs 1.5,2,2.5 --rs 2,3,4
       python3 cripto.py scan --senales

---

## ACTUALIZAR a la última versión (cualquier máquina)
Dentro de la carpeta del bot, corre otra vez el mismo `curl` de la descarga.
Siempre baja la versión más reciente del repositorio.

## NOTAS
- Cada computador guarda su propia configuración, diario y backtest en la subcarpeta `cripto/`.
- El bot necesita internet. No guarda ni pide claves.
- Es solo para análisis. Las decisiones y la ejecución de las órdenes son del usuario.
