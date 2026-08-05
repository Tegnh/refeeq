-- رفيق: مخطط قاعدة البيانات (المرحلة 1)
-- شغّل هذا الملف مرة واحدة في Supabase → SQL Editor.
-- ملاحظة: البوت يستخدم مفتاح service_role الذي يتجاوز RLS،
-- لذلك لا حاجة لسياسات RLS في مشروع شخصي لمستخدم واحد.

create table if not exists courses (
    id     bigint generated always as identity primary key,
    name   text not null unique,
    active boolean not null default true
);

create table if not exists lessons (
    id             bigint generated always as identity primary key,
    course_id      bigint not null references courses (id) on delete cascade,
    lesson_no      int not null,
    title          text not null,
    url            text,
    minutes        int,
    concept        text,
    check_question text,
    answer_key     text,
    unique (course_id, lesson_no)
);

-- صف واحد لكل درس (مستخدم واحد فقط)
create table if not exists progress (
    id           bigint generated always as identity primary key,
    lesson_id    bigint not null unique references lessons (id) on delete cascade,
    status       text not null default 'pending'
                 check (status in ('pending', 'started', 'done', 'skipped')),
    sent_at      timestamptz,
    started_at   timestamptz,
    completed_at timestamptz,
    skipped_at   timestamptz,
    answer_text  text,
    is_correct   boolean,
    skip_reason  text
);

-- صف واحد فقط (id ثابت = 1)
create table if not exists streaks (
    id               int primary key default 1 check (id = 1),
    current_streak   int not null default 0,
    longest_streak   int not null default 0,
    last_active_date date
);

-- صف واحد فقط (id ثابت = 1)
create table if not exists settings (
    id                     int primary key default 1 check (id = 1),
    reminder_time          time not null default '07:00',
    study_minutes          int not null default 20,
    paused_until           date,
    active_course_id       bigint references courses (id),
    tomorrow_override_time time
);

insert into streaks (id) values (1) on conflict do nothing;
insert into settings (id) values (1) on conflict do nothing;

-- المرحلة 2: المهام المجدولة (تصعيد التذكير + سؤال التحقق)
create table if not exists scheduled_jobs (
    id      bigint generated always as identity primary key,
    fire_at timestamptz not null,
    type    text not null check (type in ('quiz', 'nudge')),
    payload jsonb not null default '{}',
    done    boolean not null default false
);

create index if not exists scheduled_jobs_due_idx
    on scheduled_jobs (fire_at) where not done;

-- ترقية قاعدة بيانات قائمة من المرحلة 1/2 (آمن التكرار):
alter table progress add column if not exists sent_at timestamptz;
alter table progress add column if not exists skipped_at timestamptz;

-- المرحلة 2: تسليمات الإثبات العملي (صورة / PDF / نص)
create table if not exists submissions (
    id               bigint generated always as identity primary key,
    lesson_id        bigint not null references lessons (id) on delete cascade,
    file_type        text not null check (file_type in ('photo', 'pdf', 'txt')),
    telegram_file_id text,
    extracted_text   text,
    is_verified      boolean,
    feedback         text,
    created_at       timestamptz not null default now()
);

-- المرحلة 3: سجل يومي لأنماط الاستخدام (يغذّي /insights والتقرير الأسبوعي)
-- ملاحظة: is_survival_day زيادة بسيطة على الأعمدة الأصلية عشان تسجيل "يوم النجاة" فعلياً.
create table if not exists analytics_log (
    id                    bigint generated always as identity primary key,
    date                  date not null unique,
    started_without_nudge boolean,
    response_minutes      int,
    skip_reason           text,
    is_survival_day       boolean not null default false
);

-- المرحلة 4: استيعاب الملفات كمصدر كورس (core/ingest.py)
create table if not exists sources (
    id               bigint generated always as identity primary key,
    course_id        bigint not null references courses (id) on delete cascade,
    file_type        text not null check (file_type in ('pdf', 'photo', 'md', 'txt')),
    telegram_file_id text,
    title            text,
    extracted_text   text,
    created_at       timestamptz not null default now()
);

-- المرحلة 5: تقويم Google (core/calendar.py) — كل حدث ننشئه من البوت يُسجَّل هنا
-- بالتوازي مع Google نفسه، عشان نعرف مصدره ونربطه بدرس/هدف/جلسة عند الحاجة.
create table if not exists calendar_events (
    id              bigint generated always as identity primary key,
    google_event_id text not null,
    title           text not null,
    start_at        timestamptz not null,
    end_at          timestamptz not null,
    linked_type     text check (linked_type in ('lesson', 'goal', 'session', 'manual')),
    linked_id       bigint,
    created_at      timestamptz not null default now()
);

-- المرحلة 5: نظام الأهداف (core/goals.py)
-- تقدم الأهداف المرتبطة بكورس (goal_links.linked_type='course') يُحسب مباشرة
-- من جدولي lessons/progress وقت العرض (مصدر حقيقة واحد، بلا ازدواج تحديث).
-- current_value/target_metric يُستخدمان فقط للأهداف اليدوية (بدون كورس مرتبط)
-- ويتحدّثان عبر checkins.
create table if not exists goals (
    id             bigint generated always as identity primary key,
    title          text not null,
    type           text not null check (type in ('annual', 'quarterly', 'monthly')),
    period_start   date not null,
    period_end     date not null,
    status         text not null default 'active' check (status in ('active', 'done', 'abandoned')),
    parent_goal_id bigint references goals (id) on delete set null,
    target_metric  numeric,
    current_value  numeric not null default 0,
    created_at     timestamptz not null default now()
);

create table if not exists goal_links (
    id          bigint generated always as identity primary key,
    goal_id     bigint not null references goals (id) on delete cascade,
    linked_type text not null check (linked_type in ('course', 'calendar_event')),
    linked_id   bigint not null
);

create table if not exists checkins (
    id             bigint generated always as identity primary key,
    goal_id        bigint not null references goals (id) on delete cascade,
    date           date not null,
    note           text,
    progress_delta numeric not null default 0
);

-- قفل "نسخة واحدة فقط" (core/lock.py): يمنع تشغيل نسختين بنفس التوكن — سببه
-- الحقيقي تعارض getUpdates عند تليجرام وردود مكررة بنفس المحادثة.
create table if not exists bot_lock (
    id           int primary key default 1 check (id = 1),
    instance_id  text,
    hostname     text,
    acquired_at  timestamptz,
    heartbeat_at timestamptz
);

insert into bot_lock (id) values (1) on conflict do nothing;

-- تاريخ المحادثة (core/agent.py): كل دور (رسالة مستخدم / رد بوت) يُحفظ هنا،
-- ويُمرَّر آخر 10 أدوار مع كل استدعاء تصنيف نية. بدونه كان كل تصنيف يصير بمعزل
-- عن المحادثة فيسأل البوت عن قرار اتخذه المستخدم قبل رسالة وحدة.
create table if not exists conversation_turns (
    id         bigint generated always as identity primary key,
    chat_id    bigint not null,
    role       text not null check (role in ('user', 'assistant')),
    content    text not null,
    created_at timestamptz not null default now()
);

create index if not exists conversation_turns_recent_idx
    on conversation_turns (chat_id, id desc);

-- خطة الكورس المعلّقة بانتظار [اعتمد/عدّل/ألغِ] (core/ingest.py): مخزّنة هنا
-- لا بالذاكرة، عشان ما تضيع لو أعاد البوت التشغيل بعد عرض الخطة.
create table if not exists pending_plans (
    chat_id          bigint primary key,
    course_name      text not null,
    lessons          jsonb not null,
    file_type        text,
    telegram_file_id text,
    title            text,
    extracted_text   text,
    awaiting_edit    boolean not null default false,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now()
);
