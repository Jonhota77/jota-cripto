# Cómo leer las señales de jota-cripto

Guía en lenguaje sencillo para entender qué dice el bot. **Esto no es un consejo
financiero.** El bot encuentra oportunidades y las mide; la decisión de invertir,
cuánto y cuándo, es tuya y de tu equipo.

---

## Qué hace el bot, en una frase
Revisa los precios de muchas criptomonedas (o acciones), busca momentos que en el
pasado dieron buenos resultados, y te dice: **compra esto a tal precio, y véndelo
cuando llegue a la ganancia o al stop.**

---

## Las tres "señales" que busca (setups)
- **Ruptura**: el precio rompe hacia arriba un techo que venía respetando. Idea:
  cuando supera ese techo con fuerza, suele seguir subiendo un tramo.
- **Retroceso**: en una moneda que viene subiendo, el precio baja un poco (toma un
  respiro) y vuelve a subir. Idea: entrar en ese respiro, no en plena subida.
- **Rebote**: el precio cayó mucho y empieza a recuperarse. Idea: aprovechar el
  rebote. (Es el más arriesgado; a veces el bot lo descarta.)

---

## Qué significa cada parte de una señal
Ejemplo:

    >> SOLUSDT (ruptura): COMPRA a 150.00
       VENDE en 165.00 (ganancia, +10 %) o en 144.00 (stop, -4 %) con una venta OCO.

- **COMPRA a 150.00**: el precio al que conviene entrar.
- **VENDE en 165.00 (ganancia)**: el objetivo. Si el precio sube hasta ahí, ganas.
- **VENDE en 144.00 (stop)**: el freno de seguridad. Si el precio baja hasta ahí,
  vendes y aceptas una pérdida pequeña, para no perder más.
- **venta OCO**: una orden doble que pones en el exchange. Dejas puestas las dos
  ventas (ganancia y stop) al mismo tiempo; la que se cumpla primero cancela la otra.
  Así no tienes que estar mirando la pantalla.

**La regla de oro: el stop se respeta siempre. Nunca lo bajes "a ver si se
recupera".** Esa es la causa número uno de las grandes pérdidas.

---

## Por qué a veces dice "NO OPERAR"
El bot solo te da una señal de compra si pasa TRES filtros de calidad. Si falla
alguno, dice NO OPERAR y explica por qué. Los filtros son:

1. **Ventaja comprobada**: ese tipo de señal ganó dinero en el backtest (una prueba
   sobre años de historia). Si no, no la recomienda.
2. **Historial en esa moneda**: esa señal, en esa moneda en concreto, ha funcionado
   antes. Si casi nunca apareció o solía perder, la descarta.
3. **Mercado a favor**: mira al mercado general (Bitcoin para cripto, el índice S&P
   500 para acciones). Si el mercado viene cayendo, no compra, porque casi todo baja
   junto. "Mercado en contra" = mejor esperar.

Que diga NO OPERAR, o que no aparezca nada, **es información útil**, no una falla.
Muchas veces lo más rentable es no operar.

---

## Cómo se usa, día a día
1. Una vez al día corres el escaneo (`python cripto.py scan --senales`).
2. Si sale una COMPRA, la revisas con el simulador antes de decidir:

       python cripto.py plan NOMBRE
       python cripto.py sim

   El simulador te dice las probabilidades según el historial de esa moneda.
3. Si decides entrar, pones las órdenes a mano en tu exchange o bróker.
4. El tamaño de cada compra (cuánto dinero) lo decides tú. Una regla prudente
   común es arriesgar en cada operación solo un 1–2 % del total.

---

## Lo que debes tener claro
- El trading de corto plazo le hace **perder dinero a la mayoría de la gente**.
- Una señal **no es una garantía**. El bot solo inclina un poco las probabilidades
  a tu favor y te protege para que las pérdidas sean pequeñas.
- Si algo parece demasiado bueno para ser verdad, casi siempre lo es.
- Practica en papel (sin dinero real) hasta ver que de verdad funciona para ti.
