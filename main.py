#!/usr/bin/env python3
"""
translate_ru.py — перевод датасета exercises.json на русский через локальную Ollama.

Запускать из корня репозитория (там, где лежит папка exercises/).

Порядок использования:
  python translate_ru.py --discover-terms      # 1. собрать все уникальные enum-термины
  python translate_ru.py --autofill-terms      # 2. (опц.) заполнить словарь через Ollama, вычитать руками
  python translate_ru.py --test                # 3. пробный прогон на 3 файлах, без записи
  python translate_ru.py --run                 # 4. перевести всё, что ещё не переведено
  python translate_ru.py --run --limit 50      #    ...или частями
  python translate_ru.py --retry-failed        # повторить файлы, упавшие с ошибкой

Проверка качества уже переведённого (второй проход):
  python translate_ru.py --audit               # проверить ВСЕ файлы: не переведён / брак / ок
  python translate_ru.py --audit --limit 100   # проверять частями (audit тоже дергает модель)
  python translate_ru.py --fix                 # для всего, что audit пометил как проблему —
                                                # скачать чистый оригинал с upstream и перевести заново

Переопределить модели без правки файла:
  python translate_ru.py --run --translate-model qwen3:14b
  python translate_ru.py --audit --audit-model qwen3:14b

Требования: pip install requests
Ollama должна быть запущена (ollama serve), модели скачаны (ollama pull <модель>).
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

import requests

# ---------- НАСТРОЙКИ ----------
OLLAMA_HOST = "http://localhost:11434"

# разные задачи — разные модели: перевод отдаём специализированной translation-модели
# (меньше склонность к переключению языков посреди фразы), а аудит — более "рассуждающей"
# инструктивной модели (там нужна оценка качества, а не перевод как таковой)
TRANSLATE_MODEL = "translategemma:12b-it-q4_K_M"
AUDIT_MODEL = "gemma4:26b-a4b-it-qat"

ROOT = Path(".")               # запускать из корня репозитория
EXERCISES_DIR = ROOT / "exercises"
TERM_DICT_PATH = ROOT / "term_dictionary.json"
FAILED_PATH = ROOT / "translation_failed.json"
AUDIT_REPORT_PATH = ROOT / "audit_report.json"

# источник чистого оригинала на английском — для повторного перевода "с нуля",
# если локальная копия уже испорчена плохим переводом
UPSTREAM_RAW_BASE = "https://raw.githubusercontent.com/wrkout/exercises.json/master/exercises/"

ENUM_FIELDS = ["level", "force", "mechanic", "equipment", "category"]
MUSCLE_FIELDS = ["primaryMuscles", "secondaryMuscles"]
SKIP_FIELDS = {"id", "images"}

# отлов явно "зацикленной" генерации вида "подушка-подушка-подушка-подушка-подушка"
REPEAT_PATTERN = re.compile(r"(\S{2,25})(?:[-\s]\1){4,}", re.IGNORECASE)
# --------------------------------


def has_repetition_loop(text):
    return bool(isinstance(text, str) and REPEAT_PATTERN.search(text))


def find_exercise_files():
    return sorted(EXERCISES_DIR.glob("*/exercise.json"))


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def log_failed(path, error):
    failed = {}
    if FAILED_PATH.exists():
        failed = json.loads(FAILED_PATH.read_text(encoding="utf-8"))
    failed[str(path)] = str(error)
    FAILED_PATH.write_text(json.dumps(failed, ensure_ascii=False, indent=2), encoding="utf-8")


def clear_failed(path):
    if not FAILED_PATH.exists():
        return
    failed = json.loads(FAILED_PATH.read_text(encoding="utf-8"))
    failed.pop(str(path), None)
    FAILED_PATH.write_text(json.dumps(failed, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------- ОБЩЕНИЕ С OLLAMA ----------

def call_ollama(system_prompt, user_prompt, model, json_mode=True, retries=2):
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "options": {"temperature": 0.2, "repeat_penalty": 1.3, "num_ctx": 4096},
    }
    if json_mode:
        payload["format"] = "json"

    last_err = None
    for _ in range(retries + 1):
        try:
            r = requests.post(f"{OLLAMA_HOST}/api/chat", json=payload, timeout=300)
            r.raise_for_status()
            content = r.json()["message"]["content"].strip()
            return _parse_json(content)
        except Exception as e:
            last_err = e
            time.sleep(1)
    raise RuntimeError(f"Ollama request failed after {retries + 1} attempts: {last_err}")


def _parse_json(content):
    # некоторые модели всё равно оборачивают ответ в ```json ... ```
    if content.startswith("```"):
        content = content.strip("`")
        if "\n" in content:
            first_line, rest = content.split("\n", 1)
            content = rest if first_line.strip().lower() in ("json", "") else content
    return json.loads(content)


def fetch_original_english(folder_name):
    """Скачивает чистый оригинал упражнения с upstream-репозитория wrkout/exercises.json."""
    url = f"{UPSTREAM_RAW_BASE}{folder_name}/exercise.json"
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    return r.json()


# ---------- ШАГ 1: СБОР ТЕРМИНОВ (level/force/mechanic/equipment/category/muscle) ----------

def discover_terms():
    terms = {"level": set(), "force": set(), "mechanic": set(),
             "equipment": set(), "category": set(), "muscle": set()}

    for path in find_exercise_files():
        data = load_json(path)
        for field in ENUM_FIELDS:
            v = data.get(field)
            if v:
                terms[field].add(v)
        for field in MUSCLE_FIELDS:
            for m in data.get(field) or []:
                terms["muscle"].add(m)

    existing = {}
    if TERM_DICT_PATH.exists():
        existing = json.loads(TERM_DICT_PATH.read_text(encoding="utf-8"))

    result = {}
    for category, values in terms.items():
        result[category] = {}
        for v in sorted(values):
            result[category][v] = existing.get(category, {}).get(v, "")

    TERM_DICT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    total = sum(len(v) for v in result.values())
    print(f"Собрано {total} уникальных терминов -> {TERM_DICT_PATH}")
    print("Заполните переводы вручную или запустите --autofill-terms, затем ОБЯЗАТЕЛЬНО проверьте файл глазами.")


def autofill_terms():
    if not TERM_DICT_PATH.exists():
        sys.exit("Сначала запустите --discover-terms")
    terms = json.loads(TERM_DICT_PATH.read_text(encoding="utf-8"))

    system_prompt = (
        "Ты переводишь короткие термины из фитнес-датасета с английского на русский. "
        'Отвечай только JSON вида {"translation": "..."} без пояснений.'
    )

    for category, mapping in terms.items():
        for term in list(mapping.keys()):
            if mapping[term]:
                continue
            try:
                res = call_ollama(system_prompt, f"Категория: {category}. Термин: {term}", model=TRANSLATE_MODEL)
                terms[category][term] = str(res.get("translation", "")).strip()
                print(f"{category}/{term} -> {terms[category][term]}")
            except Exception as e:
                print(f"! не удалось перевести {category}/{term}: {e}")
            TERM_DICT_PATH.write_text(json.dumps(terms, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\nГотово. Это всего 40-50 строк — обязательно вычитайте term_dictionary.json руками:")
    print("это самый важный файл, любая ошибка здесь размножится на весь датасет.")


# ---------- ОПРЕДЕЛЕНИЕ "УЖЕ ПЕРЕВЕДЁН ЛИ ФАЙЛ" (по содержимому, а не по логу) ----------

def is_already_translated(data, term_dict):
    """
    Файл считается ещё НЕ переведённым, если хотя бы одно enum-поле или мышца
    всё ещё равно оригинальному английскому значению из словаря.
    """
    for field in ENUM_FIELDS:
        v = data.get(field)
        if v and v in term_dict.get(field, {}):
            return False
    for field in MUSCLE_FIELDS:
        for m in data.get(field) or []:
            if m in term_dict.get("muscle", {}):
                return False
    return True


# ---------- ШАГ 2: ПЕРЕВОД ФАЙЛОВ УПРАЖНЕНИЙ ----------

# промпт для быстрого "пакетного" перевода (весь объект сразу) — используется первым,
# это быстрее, но модели иногда сокращают списки инструкций при таком подходе
BATCH_SYSTEM_PROMPT = """Ты — профессиональный переводчик фитнес-контента с английского на русский.
Тебе дан JSON с текстовыми полями одного упражнения. Переведи значения на естественный,
понятный русский язык, сохраняя техническую точность инструкций по выполнению.

Правила:
- Верни JSON ровно с теми же ключами, что во входном объекте "fields", плюс дополнительный ключ "aliases".
- Если значение — список строк, верни список ТОЙ ЖЕ ДЛИНЫ и в том же порядке. Каждый элемент
  переводи как отдельный, самостоятельный шаг — не объединяй несколько шагов в один и не сокращай их число.
- Переводи ПОЛНОСТЬЮ. Не оставляй английские слова или фразы внутри русского текста
  (никаких "grip-ите", "shoulder width", "de facto" и подобных вставок) — если не уверен
  в переводе термина, выбери наиболее естественный русский вариант, а не гибрид языков.
- "aliases": список из 0-3 разговорных русских названий этого упражнения, которые
  реально используются в русскоязычных залах/на форумах. Если не уверен — верни пустой
  список, НЕ ПРИДУМЫВАЙ названия, которых не существует.
- Единицы измерения переводи в метрическую систему: 1 фунт -> 453,592 грамм, 1 фут -> 30 см,
  1 дюйм -> 2,54 см, 1 миля -> 1,6 км и так далее.
- Никаких пояснений и markdown — только сам JSON."""

# промпт для перевода ОДНОГО фрагмента текста (fallback-режим — гарантирует то же число строк,
# потому что вызывается по одному разу на каждый элемент списка, слиться в один ответ нечему)
SINGLE_ITEM_SYSTEM_PROMPT = """Ты — профессиональный переводчик фитнес-контента с английского на русский.
Тебе дан ОДИН фрагмент текста (например, название упражнения или один шаг инструкции).
Переведи его ПОЛНОСТЬЮ на естественный русский язык, сохраняя технический смысл.

Правила:
- Не оставляй английские слова или фразы внутри русского текста (никаких "grip-ите",
  "shoulder width", "de facto" и подобных гибридов) — если не уверен в переводе термина,
  выбери наиболее естественный русский вариант целиком.
- Единицы измерения переводи в метрическую систему: 1 фунт -> 453,592 грамм, 1 фут -> 30 см,
  1 дюйм -> 2,54 см, 1 миля -> 1,6 км и так далее.
- Не добавляй ничего от себя, не убирай смысл, не объединяй с другими шагами — тебе дан только один.
- Ответь только JSON вида {"translation": "..."}, без пояснений и markdown."""

ALIASES_SYSTEM_PROMPT = """Ты подбираешь разговорные русские названия (алиасы) упражнения из тренажёрного зала.
Если сомневаешься — верни пустой список, НЕ ПРИДУМЫВАЙ названия, которых не существует.
Ответь только JSON вида {"aliases": ["...", ...]} (0-3 элемента), без пояснений."""

AUDIT_SYSTEM_PROMPT = """Ты — редактор, проверяющий качество русского перевода фитнес-инструкций.
Тебе дан JSON с текущим содержимым карточки упражнения. Определи, есть ли брак:
- неуместно смешанные английские слова/фразы посреди русского текста (например "grip-ите",
  "shoulder width", "de facto factually's"),
- нечитаемые, оборванные или бессмысленные фрагменты,
- следы английского синтаксиса или прямого машинного мусора,
- непонятные для русского пользователя единицы измерения (фунты, футы, мили и т.п. — должны
  быть в метрической системе),
- оставшиеся непереведённые куски.

Ответь только JSON:
{"ok": true} — если текст полностью нормальный, связный русский без англицизмов не по делу,
{"ok": false, "reason": "..."} — если есть проблема, коротко опиши какая."""


def build_term_dict():
    if not TERM_DICT_PATH.exists():
        sys.exit("Сначала запустите --discover-terms (и желательно --autofill-terms)")
    return json.loads(TERM_DICT_PATH.read_text(encoding="utf-8"))


def get_text_fields(data):
    return {
        k: v for k, v in data.items()
        if k not in ENUM_FIELDS and k not in MUSCLE_FIELDS and k not in SKIP_FIELDS
    }


def validate_translation(text_fields, translated_fields):
    """Проверяет ответ модели перед тем, как его сохранять. Возвращает список проблем (пусто = всё ок)."""
    problems = []
    if not isinstance(translated_fields, dict):
        return ["ответ модели не является объектом JSON"]
    for k, original in text_fields.items():
        if k not in translated_fields:
            problems.append(f"поле '{k}' отсутствует в ответе модели")
            continue
        translated = translated_fields[k]
        if isinstance(original, list):
            if not isinstance(translated, list) or len(translated) != len(original):
                got = len(translated) if isinstance(translated, list) else type(translated).__name__
                problems.append(f"поле '{k}': ожидалось {len(original)} элементов, получено {got}")
            elif any(has_repetition_loop(item) for item in translated):
                problems.append(f"поле '{k}': похоже на зацикленную генерацию (повтор фразы)")
        elif has_repetition_loop(translated):
            problems.append(f"поле '{k}': похоже на зацикленную генерацию (повтор фразы)")
    return problems


def translate_enums(data, term_dict, warnings):
    for field in ENUM_FIELDS:
        v = data.get(field)
        if v:
            translated = term_dict.get(field, {}).get(v)
            if not translated:
                warnings.append(f"нет перевода для {field}={v}")
            else:
                data[field] = translated
    for field in MUSCLE_FIELDS:
        new_list = []
        for m in data.get(field) or []:
            translated = term_dict.get("muscle", {}).get(m)
            if not translated:
                warnings.append(f"нет перевода для мышцы={m}")
                translated = m
            new_list.append(translated)
        data[field] = new_list
    return data


def build_equipment_hint(data, term_dict):
    """
    Подсказка модели: правильное русское слово для инвентаря этого упражнения,
    построенная детерминированно из term_dictionary.json (не через ИИ) — чтобы модель
    не путала гантели/штангу/гирю в названии и инструкциях, полагаясь на самый
    частый в её обучающих данных вариант, а не на то, что реально в оригинале.
    """
    eq = data.get("equipment")
    if not eq:
        return ""
    ru_eq = term_dict.get("equipment", {}).get(eq)
    if not ru_eq:
        return ""
    return (
        f'\n\nВажно: инвентарь этого упражнения — "{ru_eq}". Если в названии или в тексте '
        f'упоминается конкретный инвентарь, используй именно слово "{ru_eq}", а не название '
        f"другого инвентаря (не путай гантели/штангу/гирю и т.п., даже если так называется "
        f"более известный похожий вариант упражнения)."
    )


def try_batch_translate(text_fields, model, hint="", attempts=2):
    """Быстрый путь: перевести весь объект одним запросом. Возвращает None, если не прошло проверку."""
    problems = None
    for attempt in range(1, attempts + 1):
        try:
            raw_result = call_ollama(
                BATCH_SYSTEM_PROMPT, json.dumps({"fields": text_fields}, ensure_ascii=False) + hint, model=model
            )
        except Exception as e:
            problems = [str(e)]
            continue
        candidate = raw_result.get("fields", raw_result)
        problems = validate_translation(text_fields, candidate)
        if not problems:
            # модель иногда кладёт aliases рядом с "fields", а не внутри
            if "aliases" not in candidate and isinstance(raw_result, dict) and "aliases" in raw_result:
                candidate = dict(candidate)
                candidate["aliases"] = raw_result["aliases"]
            return candidate
    print(f"   пакетный перевод не подошёл ({problems}) -> перехожу на построчный режим (медленнее, но надёжно)")
    return None


def translate_single_text(text, field_name, exercise_name, model, full_context=None, index=None, hint="", max_attempts=3):
    """Переводит ОДИН фрагмент текста. Гарантированно не может 'потерять строки' — на входе одна, на выходе одна."""
    context_note = ""
    if full_context and len(full_context) > 1:
        numbered = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(full_context))
        context_note = (
            f"\n\nПолный список шагов упражнения — только для контекста и связности "
            f"(переводить нужно ТОЛЬКО шаг №{index + 1}, остальные не переводи и не включай в ответ):\n{numbered}"
        )
    user_prompt = f'Упражнение: "{exercise_name}"\nПоле: {field_name}\nПереведи: "{text}"{context_note}{hint}'

    last_problem = "неизвестная ошибка"
    for attempt in range(1, max_attempts + 1):
        try:
            result = call_ollama(SINGLE_ITEM_SYSTEM_PROMPT, user_prompt, model=model)
            translation = str(result.get("translation", "")).strip()
        except Exception as e:
            last_problem = str(e)
            continue
        if not translation:
            last_problem = "пустой ответ"
        elif has_repetition_loop(translation):
            last_problem = "зацикленная генерация"
        else:
            return translation
        print(f"      попытка {attempt}/{max_attempts} перевода '{text[:50]}' не удалась: {last_problem}")

    raise RuntimeError(f"не удалось перевести {field_name}={text!r} после {max_attempts} попыток ({last_problem})")


def generate_aliases(exercise_name_ru, model):
    try:
        result = call_ollama(ALIASES_SYSTEM_PROMPT, f'Упражнение: "{exercise_name_ru}"', model=model)
        aliases = result.get("aliases", [])
        return aliases if isinstance(aliases, list) else []
    except Exception:
        return []


def translate_data(data, term_dict, model=None):
    """
    Переводит один объект exercise.json (в памяти) и возвращает (результат, предупреждения).
    Сначала пробует быстрый пакетный перевод; если модель "сжала" список инструкций —
    автоматически переходит на построчный перевод, где это структурно невозможно.
    """
    model = model or TRANSLATE_MODEL
    text_fields = get_text_fields(data)
    exercise_name_en = data.get("name", "")
    hint = build_equipment_hint(data, term_dict)

    translated_fields = try_batch_translate(text_fields, model, hint=hint)

    if translated_fields is None:
        translated_fields = {}
        for key, value in text_fields.items():
            if isinstance(value, list):
                translated_fields[key] = [
                    translate_single_text(item, key, exercise_name_en, model, full_context=value, index=i, hint=hint)
                    for i, item in enumerate(value)
                ]
            else:
                translated_fields[key] = translate_single_text(value, key, exercise_name_en, model, hint=hint)

    result_data = dict(data)
    for k in text_fields:
        result_data[k] = translated_fields.get(k, text_fields[k])

    name_ru = result_data.get("name", exercise_name_en)
    if "aliases" in translated_fields and isinstance(translated_fields["aliases"], list):
        result_data["aliases"] = translated_fields["aliases"]
    else:
        result_data["aliases"] = generate_aliases(name_ru, model)

    warnings = []
    result_data = translate_enums(result_data, term_dict, warnings)
    return result_data, warnings


def translate_file(path, term_dict, dry_run=False, model=None):
    data = load_json(path)
    result_data, warnings = translate_data(data, term_dict, model=model)
    if dry_run:
        print(json.dumps(result_data, ensure_ascii=False, indent=2))
    else:
        save_json(path, result_data)
        clear_failed(path)
    return warnings


def run(limit=None, only=None, dry_run=False):
    term_dict = build_term_dict()
    files = find_exercise_files()
    if only:
        files = [f for f in files if only in str(f)]

    todo = [f for f in files if not is_already_translated(load_json(f), term_dict)]
    if limit:
        todo = todo[:limit]

    print(f"К переводу: {len(todo)} из {len(files)} файлов (остальные уже переведены)")

    for i, path in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {path}")
        try:
            warnings = translate_file(path, term_dict, dry_run=dry_run)
            for w in warnings:
                print(f"   ! {w}")
        except Exception as e:
            print(f"   ОШИБКА: {e}")
            log_failed(path, e)


def retry_failed():
    if not FAILED_PATH.exists():
        print("Файла с ошибками нет — нечего повторять.")
        return
    failed = json.loads(FAILED_PATH.read_text(encoding="utf-8"))
    term_dict = build_term_dict()
    for p in list(failed.keys()):
        path = Path(p)
        print(f"Повтор: {path}")
        try:
            warnings = translate_file(path, term_dict)
            for w in warnings:
                print(f"   ! {w}")
        except Exception as e:
            print(f"   снова ошибка: {e}")
            log_failed(path, e)


# ---------- ВТОРОЙ ПРОХОД: АУДИТ КАЧЕСТВА И ПРИНУДИТЕЛЬНОЕ ИСПРАВЛЕНИЕ ----------

# для этих пар инвентаря чаще всего путается перевод (гантель <-> штанга и т.п.) —
# проверяем это ДЕТЕРМИНИРОВАННО по имени папки, не полагаясь на суждение модели
EQUIPMENT_NAME_HINTS = [
    ("dumbbell", ("гантел",)),
    ("barbell", ("штанг",)),
    ("kettlebell", ("гир",)),
]


def check_name_equipment_mismatch(folder_name, translated_name):
    """Деревянная, но надёжная проверка: если в оригинальном id было 'Dumbbell', а в переводе
    названия нет корня 'гантел', зато есть корень другого инвентаря — это правда перепутано."""
    original_lower = folder_name.lower().replace("_", " ").replace("-", " ")
    translated_lower = (translated_name or "").lower()
    for eng_word, ru_roots in EQUIPMENT_NAME_HINTS:
        if eng_word not in original_lower:
            continue
        if any(root in translated_lower for root in ru_roots):
            continue  # всё совпадает, ок
        for other_eng, other_roots in EQUIPMENT_NAME_HINTS:
            if other_eng != eng_word and any(root in translated_lower for root in other_roots):
                return f"в оригинале '{eng_word}', а в названии перевода — '{other_eng}' (перепутан инвентарь)"
    return None


def validate_audit_response(result):
    if not isinstance(result, dict) or "ok" not in result or not isinstance(result.get("ok"), bool):
        return False
    reason = str(result.get("reason", ""))
    if has_repetition_loop(reason):
        return False
    # признаки утечки/обрыва JSON внутри текстового объяснения — так быть не должно
    if any(ch in reason for ch in "{}") or reason.count('"') % 2 != 0:
        return False
    return True


def audit_file(data, folder_name=None, model=None, max_attempts=2):
    """Возвращает (ok: bool, reason: str). Если сам аудитор деградирует, переспрашивает, а не верит с первого раза."""
    model = model or AUDIT_MODEL
    text_fields = get_text_fields(data)

    # быстрая бесплатная проверка без обращения к модели: зацикленная генерация
    for v in text_fields.values():
        values = v if isinstance(v, list) else [v]
        for item in values:
            if has_repetition_loop(item):
                return False, "зацикленная генерация (обнаружено по шаблону)"

    # ещё одна бесплатная и НАДЁЖНАЯ (не зависит от суждения модели) проверка:
    # не перепутан ли инвентарь в названии (гантель/штанга/гиря)
    if folder_name:
        mismatch = check_name_equipment_mismatch(folder_name, data.get("name", ""))
        if mismatch:
            return False, mismatch

    last_result = None
    for attempt in range(1, max_attempts + 1):
        try:
            result = call_ollama(AUDIT_SYSTEM_PROMPT, json.dumps(text_fields, ensure_ascii=False), model=model)
        except Exception:
            continue
        if validate_audit_response(result):
            last_result = result
            break

    if last_result is None:
        return False, "аудитор не смог дать внятный ответ — стоит перепроверить вручную"

    if last_result.get("ok"):
        return True, ""
    return False, str(last_result.get("reason", "модель отметила проблему"))


def run_audit(limit=None, only=None):
    term_dict = build_term_dict()
    files = find_exercise_files()
    if only:
        files = [f for f in files if only in str(f)]
    if limit:
        files = files[:limit]

    report = {}
    for i, path in enumerate(files, 1):
        data = load_json(path)
        if not is_already_translated(data, term_dict):
            report[str(path)] = {"status": "untranslated", "reason": ""}
            print(f"[{i}/{len(files)}] {path}: НЕ ПЕРЕВЕДЁН")
            continue
        try:
            ok, reason = audit_file(data, folder_name=path.parent.name)
        except Exception as e:
            ok, reason = False, f"ошибка проверки: {e}"
        status = "ok" if ok else "degraded"
        report[str(path)] = {"status": status, "reason": reason}
        print(f"[{i}/{len(files)}] {path}: {'ок' if ok else 'БРАК — ' + reason}")

    AUDIT_REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    bad = [p for p, v in report.items() if v["status"] != "ok"]
    print(f"\nИтого: {len(bad)} из {len(files)} требуют перевода/исправления.")
    print(f"Список сохранён в {AUDIT_REPORT_PATH}. Запустите --fix, чтобы исправить их.")


def fix_flagged(limit=None):
    if not AUDIT_REPORT_PATH.exists():
        sys.exit("Сначала запустите --audit")
    report = json.loads(AUDIT_REPORT_PATH.read_text(encoding="utf-8"))
    term_dict = build_term_dict()
    to_fix = [p for p, v in report.items() if v["status"] != "ok"]
    if limit:
        to_fix = to_fix[:limit]

    print(f"Будет исправлено: {len(to_fix)} файлов (свежий перевод с чистого оригинала wrkout)")

    for i, p in enumerate(to_fix, 1):
        path = Path(p)
        folder_name = path.parent.name
        print(f"[{i}/{len(to_fix)}] {path}  <- оригинал: {folder_name}")
        try:
            original = fetch_original_english(folder_name)
            result_data, warnings = translate_data(original, term_dict)
            save_json(path, result_data)
            for w in warnings:
                print(f"   ! {w}")

            still_mismatch = check_name_equipment_mismatch(folder_name, result_data.get("name", ""))
            if still_mismatch:
                print(f"   ! после перевода несоответствие осталось: {still_mismatch}")
                print("   ! файл сохранён (перевод обновлён), но требует ручной правки этого места")
                report[p] = {"status": "degraded", "reason": f"после --fix: {still_mismatch}"}
            else:
                report[p] = {"status": "ok", "reason": ""}
                clear_failed(path)
            AUDIT_REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"   ОШИБКА: {e}")
            log_failed(path, e)

    print("\nГотово. Aliases для исправленных файлов сгенерированы заново — если правили их")
    print("руками раньше в этих же файлах, проверьте ещё раз после --fix.")


def main():
    global TRANSLATE_MODEL, AUDIT_MODEL
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--discover-terms", action="store_true")
    parser.add_argument("--autofill-terms", action="store_true")
    parser.add_argument("--test", action="store_true", help="пробный прогон на 3 файлах, без записи")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--audit", action="store_true", help="проверить все файлы: не переведён / брак / ок")
    parser.add_argument("--fix", action="store_true", help="исправить всё, что audit пометил как проблему")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--only", type=str, default=None, help="подстрока пути, например Barbell_Curl")
    parser.add_argument("--translate-model", type=str, default=None, help="переопределить модель перевода")
    parser.add_argument("--audit-model", type=str, default=None, help="переопределить модель аудита")
    args = parser.parse_args()

    if args.translate_model:
        TRANSLATE_MODEL = args.translate_model
    if args.audit_model:
        AUDIT_MODEL = args.audit_model

    if not EXERCISES_DIR.exists():
        sys.exit(f"Не найдена папка {EXERCISES_DIR} — запускайте скрипт из корня репозитория")

    if args.discover_terms:
        discover_terms()
    elif args.autofill_terms:
        autofill_terms()
    elif args.test:
        run(limit=3, dry_run=True)
    elif args.retry_failed:
        retry_failed()
    elif args.audit:
        run_audit(limit=args.limit, only=args.only)
    elif args.fix:
        fix_flagged(limit=args.limit)
    elif args.run:
        run(limit=args.limit, only=args.only)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
