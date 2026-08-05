-- رفيق: توسعة تقويم Google (CRUD كامل + مزامنة + تذكيرات محلية)
-- آمن التكرار مثل schema.sql — شغّله في Supabase → SQL Editor بعد schema.sql.

-- calendar_events: حقول إضافية للتعديل الجزئي، التكرار، الحذف الناعم، وحالة المزامنة
-- مع Google. google_event_id يصير nullable لأن صف الحدث يُنشأ أولاً بحالة
-- sync_status='pending' قبل استدعاء Google، فلو فشل الاستدعاء يبقى الصف موجوداً
-- ومسجَّلاً بالخطأ بدل ما يختفي بصمت.
alter table calendar_events alter column google_event_id drop not null;
alter table calendar_events add column if not exists description text;
alter table calendar_events add column if not exists location text;
alter table calendar_events add column if not exists reminder_minutes int[] not null default '{}';
alter table calendar_events add column if not exists recurrence text;
alter table calendar_events add column if not exists deleted_at timestamptz;
alter table calendar_events add column if not exists sync_status text not null default 'synced';
alter table calendar_events add column if not exists sync_error text;
alter table calendar_events add column if not exists updated_at timestamptz not null default now();

alter table calendar_events drop constraint if exists calendar_events_sync_status_check;
alter table calendar_events add constraint calendar_events_sync_status_check
    check (sync_status in ('pending', 'synced', 'failed'));

create index if not exists calendar_events_active_idx
    on calendar_events (start_at) where deleted_at is null;

-- settings: يُنقل GOOGLE_REFRESH_TOKEN من متغيرات البيئة إلى هنا، عشان يصير
-- إعادة الربط ممكناً من داخل البوت (أمر /link_calendar) بدون إعادة نشر.
alter table settings add column if not exists google_refresh_token text;

-- scheduled_jobs: تتبّع محاولات الفشل بدل الفشل الصامت، ونوع 'reminder' الجديد
-- لتذكيرات أحداث التقويم (reminder_minutes قبل بداية الحدث)، وعمود event_id للأحداث.
alter table scheduled_jobs add column if not exists attempts int not null default 0;
alter table scheduled_jobs add column if not exists last_error text;
alter table scheduled_jobs add column if not exists event_id bigint references calendar_events (id) on delete cascade;

alter table scheduled_jobs drop constraint if exists scheduled_jobs_type_check;
alter table scheduled_jobs add constraint scheduled_jobs_type_check
    check (type in ('quiz', 'nudge', 'reminder'));
