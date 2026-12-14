# Локальная лаборатория голосового ИИ на RTX 3090

Только стенд: без SIP, CRM и платных облачных запросов. Не запускать одновременно
с действующим агентом. Не публиковать Ollama или TTS в Интернет. Для первого
испытания использовать собственную запись, без персональных данных клиентов.

## 1. Окружение

Предпочтительно Linux или WSL2 с доступом к NVIDIA GPU. Если Ollama уже работает
в Windows, проверить доступность из WSL: loopback в разных сетевых пространствах
не всегда совпадает. Размещать все три компонента в одном доверенном сетевом
контуре, доступном через 127.0.0.1. Не менять существующую конфигурацию Ollama
без проверки. Проверить nvidia-smi и поддерживаемую драйвером версию CUDA.

Создать отдельный рабочий каталог и отдельное Python 3.12 окружение для тестов.
В этом окружении установить зависимости проекта и T-one из проверенного коммита:

```bash
python3.12 -m venv .venv-voice-lab
source .venv-voice-lab/bin/activate
python -m pip install -r requirements.txt "numpy>=1.26,<3"
python -m pip install "tone @ git+https://github.com/voicekit-team/T-one.git@3c5b6c015038173840e62cea99e10cdb1c759116"
python -m pip check
```

T-one/kenlm могут требовать системных инструментов сборки. Не изменять
производственный Python. После успешной установки сохранить pip freeze
и версии драйвера/моделей в приватный отчёт стенда.

## 2. Артефакты T-one

Явно скачать один раз, если доступ к Hugging Face и лицензии подтверждены.
Не использовать клиентские записи для загрузки артефактов.

```bash
mkdir -p ./local-models/tone
python -c 'from tone.pipeline import StreamingCTCPipeline; StreamingCTCPipeline.download_from_hugging_face("./local-models/tone")'
```

Ожидаются model.onnx и kenlm.bin. Сохранить SHA256 обоих файлов вне репозитория.
Скрипт benchmark не скачивает веса. Не добавлять веса или аудио в Git.

## 3. LLM и TTS

Проверить `ollama list` и `ollama ps`. Для первого прогона использовать
локальную уже установленную небольшую Qwen с явным идентификатором.
Не использовать облачные модели Ollama. Проверить лицензии конкретных весов.

Для TTS кандидат: Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice, пресет vivian;
сравнить с 1.7B только если качество 0.6B недостаточно. vLLM-Omni устанавливать
в отдельное окружение, строго совместимое с драйвером и версией vLLM:
https://docs.vllm.ai/projects/vllm-omni/en/stable/getting_started/installation/gpu/

Пример команды для проверенной совместимой установки (не готовая гарантия
работы на RTX 3090, не запускается автоматически):

```bash
vllm serve Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice --omni --host 127.0.0.1 --port 8091
```

До запуска на общей GPU изучить конфигурацию стадий:
https://docs.vllm.ai/projects/vllm-omni/en/stable/configuration/stage_configs/
Ограничивать gpu_memory_utilization для каждой стадии и max_num_seqs; точные
значения подобрать после отдельного запуска TTS. Не применять чужую
конфигурацию, рассчитанную на H100 или RTX 4090, без измерений.
Для PCM streaming необходим async_chunk и response_format=pcm.
https://docs.vllm.ai/projects/vllm-omni/en/stable/user_guide/examples/online_serving/text_to_speech/

Не гарантируем, что стандартная конфигурация TTS и LLM помещаются вместе в 24 GB.
Порядок: TTS отдельно, LLM отдельно, затем совместно; начать с одного запроса,
проверить пиковую VRAM, оставить запас не менее 2 GiB как предварительный
операционный ориентир. При OOM не запускать массовые повторные запросы.
Снизить модель/контекст/число параллельных задач или перенести один провайдер.

## 4. Проверка готовности

Подставить точное имя из ollama list вместо YOUR_LOCAL_QWEN.

```bash
python -m scripts.local_voice_preflight \
  --tone-dir ./local-models/tone \
  --llm-model YOUR_LOCAL_QWEN \
  --tts-model Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice
```

Код 0 означает только наличие предпосылок. Код 2 — отсутствуют предпосылки.
Проверка не загружает модели, не запускает вывод и не подтверждает CUDA.

## 5. Испытание

Подготовить mono PCM16 LE WAV 8000 Hz, не более 60 секунд.
Например, при установленном ffmpeg:

```bash
ffmpeg -i own_test_recording.wav -ac 1 -ar 8000 -c:a pcm_s16le test_8k.wav
python -m scripts.benchmark_local_voice \
  --wav test_8k.wav \
  --tone-dir ./local-models/tone \
  --llm-model YOUR_LOCAL_QWEN \
  --tts-model Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice \
  --voice vivian --runs 3
```

Первый прогон — диагностический, не статистический. Для сравнения выполнить
отдельный прогрев и серию на одинаковых тестовых фразах, зафиксировать cold/warm
латентность, VRAM, нагрузку CPU, качество и сбои. Не считать P95 по трём
образцам достоверной оценкой эксплуатации. Отчёт текущего benchmark измеряет
первый PCM в счётчик, не звук абонента; нет VAD и реального duplex media.

## 6. Переход на стендовую телефонию

После подтверждения реальной работы моделей: измерить 1, 2, 4 сессии,
подключить проверенный дуплексный медиамаршрут, затем тестировать разрешённые
внутренние номера. Яндекс остаётся эталонным/резервным кандидатом.
Основная ветка и рабочий сервер не изменяются.
