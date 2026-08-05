-- رفيق: ترقية 004 — تاريخ المحادثة (conversation_turns)
-- الصقها كاملة في Supabase → SQL Editor وشغّلها مرة واحدة. آمنة التكرار.
--
-- ليش؟
-- كان تصنيف نية كل رسالة يصير بمعزل تام عن المحادثة (ما فيه إلا متغيّر واحد
-- بالذاكرة للإجراء المعلّق). النتيجة أخطاء متكررة بمحادثات حقيقية، أوضحها:
-- المستخدم غيّر الكورس النشط لـ Git، وبالرسالة اللي بعدها مباشرة سأله البوت
-- "ما الكورس اللي تبي تبدأ به؟" كأن القرار ما صار.
--
-- الحين كل دور (رسالة المستخدم + رد البوت) يُحفظ هنا، ويُجلب آخر 10 أدوار
-- ويُمرَّر مع كل استدعاء تصنيف نية (core/agent.py).
--
-- ⚠️ هذا الملف ينشئ جدولاً جديداً فقط — ما يعدّل ولا يحذف أي جدول أو عمود قائم.

create table if not exists conversation_turns (
    id         bigint generated always as identity primary key,
    chat_id    bigint not null,
    role       text not null check (role in ('user', 'assistant')),
    content    text not null,
    created_at timestamptz not null default now()
);

-- الاستعلام الوحيد على الجدول: آخر N دور لمحادثة واحدة.
create index if not exists conversation_turns_recent_idx
    on conversation_turns (chat_id, id desc);

-- ملاحظة صيانة: الجدول ينمو بلا حد نظرياً. لمستخدم واحد النمو تافه، وإذا كبر
-- يوماً تكفي جملة تنظيف يدوية مثل:
--   delete from conversation_turns where created_at < now() - interval '90 days';

notify pgrst, 'reload schema';
