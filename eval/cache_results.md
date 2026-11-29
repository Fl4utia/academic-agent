# Efecto de Redis en la latencia

## Caché de respuestas (misma pregunta, sesión nueva)

| Pregunta | Sin caché (ms) | Con caché Redis (ms) |
|---|---|---|
| ¿Qué dispositivos multimodales se utilizaron en el experimento? | 24,627 | 8 |
| ¿Cuántos participantes hubo y cuál fue su edad promedio? | 15,798 | 7 |
| ¿Qué estímulo auditivo se utilizó y cuánto duró? | 19,103 | 9 |
| ¿Cómo se obtuvo la frecuencia cardiaca de los participantes? | 24,356 | 5 |
| ¿Qué algoritmos de Py-Feat se usaron para detectar emociones? | 19,042 | 6 |
| **Promedio** | **20,585** | **7** (≈2940.7× más rápido) |

## Caché de embeddings de consultas (vLLM vs Redis)

| | Latencia media (ms) |
|---|---|
| Embedding calculado en vLLM (miss) | 94.3 |
| Embedding leído de Redis (hit) | 0.7 |
