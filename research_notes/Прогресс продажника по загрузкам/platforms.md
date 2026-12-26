# Как платформы коучинга и контроля качества показывают прогресс продажника/оператора во времени

Контекст для переноса: Analis оценивает одного продажника по загрузкам (примерно раз в неделю, 5–10 чатов). Метрика по навыку или ошибке: доля чатов с ошибкой среди чатов, где ошибка была возможна.

Общее замечание об источниках. Хорошая публичная документация нашлась у Zendesk QA (бывший Klaus) и у Gong. По Observe.AI, Cresta, Level AI и MaestroQA есть только маркетинговые страницы и блоги. По Balto, Outreach Kaia, Salesloft, Chorus/ZoomInfo, Allego и Second Nature публичной документации о трендах во времени найти не удалось (подробнее в разделах «Пробелы»). Часть страниц справки Gong помечена как устаревшая (stale).

## 1. С чем сравнивают: прошлый период, базовый уровень, скользящее окно, среднее по команде, цели

### Вывод
Почти везде основа такая: выбранный период (пресеты 30/90 дней, «этот месяц» или произвольный диапазон) плюс график по неделям или месяцам. Сравнение с прошлым периодом встречается точечно (Zendesk QA, карточка групп категорий). Сравнение со средним по команде и цветовые пороги «цель выполнена / нет» распространены широко. Явный выбор базового уровня («с начала коучинга») из документации подтвердить не удалось, он встречается только в маркетинговых формулировках.

### Найденные факты
- Zendesk QA: дашборды по умолчанию показывают «Last 30 days». Пресеты отсчитываются от текущего периода: «Last 3 days» означает позавчера, вчера и сегодня. Произвольный диапазон включает обе граничные даты. Детализация по дате: Day / Week / Month / Quarter. — [Zendesk: About dashboards in Zendesk QA](https://support.zendesk.com/hc/en-us/articles/7043701144858-About-dashboards-in-Zendesk-QA)
- Zendesk QA: карточка эффективности групп категорий (Category group performance) сравнивает баллы групп «to the previous period». У остальных KPI-карточек (IQS, Pass rate, Reviews) сравнение с прошлым периодом в документации не описано. — [Zendesk: Understanding the Reviews dashboard](https://support.zendesk.com/hc/en-us/articles/7043724913690-Understanding-the-Reviews-dashboard-in-Zendesk-QA)
- Zendesk QA: на дашборде опросов есть явный расчёт «period-over-period growth… in comparison to the previous period», но это касается опросов, а не IQS. — [Zendesk QA (выдача поиска, статья о дашборде опросов)](https://support.zendesk.com/hc/en-us/articles/7043759414042-Using-the-surveys-dashboard)
- Zendesk QA: на карточках категорий порог 80% задан жёстко. Карточка показывает, какие категории выше 80%, а какие на 0%. Pass rate по умолчанию тоже 80%. — [Zendesk: Understanding the Reviews dashboard](https://support.zendesk.com/hc/en-us/articles/7043724913690-Understanding-the-Reviews-dashboard-in-Zendesk-QA); [Zendesk: Setting and monitoring pass rates](https://support.zendesk.com/hc/en-us/articles/7043668650266-Setting-and-monitoring-pass-rates-in-Zendesk-QA)
- Gong Initiative boards: пресеты «last 90 days, last 30 days, this month, this week» или произвольная дата. График показывает принятие «over the specified period». Сравнение с прошлым периодом или с базовым уровнем до запуска инициативы в документации не описано. — [Gong: Track adoption of strategic initiatives](https://help.gong.io/docs/track-adoption-of-strategic-initiatives)
- Gong Initiative boards: при настройке задаётся, «what percentage is considered high and low». От этого зависит цвет ячеек: зелёный — цель выполнена, красный — нет. Верхняя строка таблицы — «the team's average adoption, per tracker». Ниже идут строки по командам или людям. — [Gong: Track adoption of strategic initiatives](https://help.gong.io/docs/track-adoption-of-strategic-initiatives)
- Gong Team stats: можно смотреть итог по команде или по строке на человека, а также выбрать несколько команд или участников для сравнения. Есть целевые диапазоны из исследований Gong, например talk ratio около 43:57, question rate от 18 в час, interactivity от 5. Сравнение с прошлым периодом на странице не описано. — [Gong: Understand your team's call stats](https://help.gong.io/docs/understand-your-team-s-call-stats)
- Gong, отчёты по скоркартам в Salesforce: готовые отчёты показывают средний балл по месяцам для каждого продажника и менеджера за скользящие две фискальные четверти, рейтинги — за последние 30 дней. Источник — пересказ поисковой системы, сама страница не открывалась. — [Gong: Reports in Salesforce](https://help.gong.io/hc/en-us/articles/360037998252-Reports-in-Salesforce)
- Cresta: в планах коучинга для каждого агента задаются цели по фокусным навыкам, и выполнение измеряется относительно этой же договорённости. — [Cresta: Agent coaching guide](https://cresta.com/guides/agent-coaching)
- Revenue.io рекомендует сравнивать с базовым уровнем, с параллельной контрольной группой или с подобранной похожей группой. Ранжировать менеджеров «solely by their team's score increase» не советует: на траекторию влияют стартовый балл, текучка и состав выборки. — [Revenue.io: Measure whether your sales coaching program is actually working](https://www.revenue.io/blog/measure-whether-your-sales-coaching-program-is-actually-working)
- Внутренний справочник GitLab для менеджеров SA (это не документация Gong) советует сравнивать текущий период с прошлыми и выбирать 2–3 зоны роста. — [GitLab Handbook: Gong Scorecards](https://handbook.gitlab.com/handbook/solutions-architects/sa-manager/gong-scorecards)

### Выводы для Analis
- Отраслевой стандарт выглядит так: ряд по периодам (неделя или месяц) плюс выбор диапазона. Ни одна найденная платформа не держит «выжимку прошлого» как отдельную сущность: прошлое — это просто точки на графике или выбранный диапазон.
- Цветовые пороги «высоко / низко» на ячейке навыка (Gong) и фиксированные 80% (Zendesk) — простой способ показать уровень без сравнения во времени. В Analis похожим может быть порог доли ошибок.
- Строку «среднее по команде» сверху таблицы в Analis с одним продажником перенести нельзя. Ближайший аналог — «среднее за всю историю продажника» как опорная строка.

### Пробелы
- Не удалось подтвердить, что у Gong в Insights > Team > Scorecards есть переключатель «vs previous period» или дельта. Описаны только сравнение по команде и экспорт в CSV ([Gong: All about scorecards](https://help.gong.io/all-about-scorecards)).
- У Salesloft, Outreach Kaia, Chorus/ZoomInfo, Balto и Allego документацию о сравнениях во времени найти не удалось.

## 2. Как платформы справляются с малыми выборками на продажника за период

### Вывод
Явных порогов «минимум N оценок» или надписи «недостаточно данных» на уровне продажника не нашлось ни у одной платформы. Самый перенимаемый приём — у Zendesk QA: рядом с трендом показывать число оценок, чтобы человек сам судил о надёжности. Gong применяет порог «минимум 4 звонка» только к темам разговора.

### Найденные факты
- Zendesk QA, карточка Quality scores over time: «You can also view the number of reviews created to understand trend reliability». Тренд строится по неделям. — [Zendesk: Understanding the Reviews dashboard](https://support.zendesk.com/hc/en-us/articles/7043724913690-Understanding-the-Reviews-dashboard-in-Zendesk-QA)
- Zendesk QA: минимальный размер выборки ни для одной карточки не упоминается. — [Zendesk: Understanding the Reviews dashboard](https://support.zendesk.com/hc/en-us/articles/7043724913690-Understanding-the-Reviews-dashboard-in-Zendesk-QA)
- Gong Team stats: тема засчитывается, только если встретилась минимум в четырёх звонках, иначе показывается N/A. Звонки с interactivity вне 1–10 и talk ratio вне 1–99% исключаются из этих метрик. — [Gong: Understand your team's call stats](https://help.gong.io/docs/understand-your-team-s-call-stats)
- Gong Initiative boards: минимальная выборка не указана. По клику на цифру открывается список конкретных звонков или сделок, из которых она сложилась. — [Gong: Track adoption of strategic initiatives](https://help.gong.io/docs/track-adoption-of-strategic-initiatives)
- Zendesk QA: по клику на балл открываются оценённые разговоры, из которых он сложился. — [Zendesk: About dashboards in Zendesk QA](https://support.zendesk.com/hc/en-us/articles/7043701144858-About-dashboards-in-Zendesk-QA)
- Revenue.io: «Keep the counts behind the percentages»; «Small samples… add uncertainty»; «Multiple calls from one rep are not independent evidence about many different reps». — [Revenue.io](https://www.revenue.io/blog/measure-whether-your-sales-coaching-program-is-actually-working)
- Gong о ритме коучинга: начинать с одной оценённой скоркарты на продажника в неделю, потом увеличивать. Источник — пересказ поисковой системы по страницам коучинга Gong. — [Gong: Coaching for account executives](https://help.gong.io/docs/coaching-for-account-executives)

### Выводы для Analis
- Рядом с каждой долей показывать «k из n» (например, «2 из 4 чатов, где ошибка была возможна») — это прямой перенос приёма Zendesk и совета Revenue.io.
- Порог вида «меньше X подходящих чатов — не показываем долю или помечаем серым» в отрасли прямо не задокументирован, но совпадает с логикой Gong по темам (минимум 4 звонка, иначе N/A).
- Клик по цифре со списком конкретных чатов — стандарт у Gong и Zendesk, он помогает доверять маленьким цифрам.

### Пробелы
- Нигде не нашлось доверительных интервалов, звёздочек «мало данных» или байесовского сглаживания в интерфейсе. Возможно, они есть внутри продуктов, но публично не описаны.

## 3. Как считается балл и тренд агента в QA-платформах

### Вывод
Балл почти всегда считается как среднее по оценкам за период. N/A исключается из знаменателя. Тренд — это то же среднее, разбитое по неделям или месяцам. Скользящих средних и накопительных итогов в найденной документации нет.

### Найденные факты
- Zendesk QA: IQS — «The average of all manual review scores received or given during a specific period, expressed as a percentage». Формула: IQS = (review_score1 + review_score2 + …) / (число оценок) × 100. — [Zendesk: Reviews dashboard calculations](https://support.zendesk.com/hc/en-us/articles/7043701093786-About-the-Zendesk-QA-Reviews-dashboard-calculations)
- Zendesk QA: балл категории = (выбранное − минимум шкалы) / (максимум − минимум) × 100. Балл оценки — взвешенное среднее категорий. Критическая категория ниже 50% обнуляет всю оценку или её группу. — [Zendesk: Reviews dashboard calculations](https://support.zendesk.com/hc/en-us/articles/7043701093786-About-the-Zendesk-QA-Reviews-dashboard-calculations)
- Zendesk QA: категории с N/A исключаются из расчёта. Если N/A все категории, у оценки нет балла. Внутри группы, проваленной критической категорией, N/A считается как 0. — [Zendesk: Reviews dashboard calculations](https://support.zendesk.com/hc/en-us/articles/7043701093786-About-the-Zendesk-QA-Reviews-dashboard-calculations)
- Gong, скоркарты: вопросы с N/A исключаются, веса остальных пересчитываются. Пропущенный вопрос считается минимальным значением. Скоркарты, заполненные ИИ, помечены «Scored by: Gong AI» и «do not count as active manager coaching». — [Gong: All about scorecards](https://help.gong.io/all-about-scorecards)
- Gong Team stats: «Gong calculates each stat per call, then averages it across the team member's calls». — [Gong: Understand your team's call stats](https://help.gong.io/docs/understand-your-team-s-call-stats)
- Gong Initiative boards: принятие считается как процент звонков (или сделок), где упомянут трекер. Знаменатель — все звонки, попавшие на доску. Звонки вне фильтров трекера (например, трекер только для этапа discovery) исключаются из расчёта этого трекера. — [Gong: Track adoption of strategic initiatives](https://help.gong.io/docs/track-adoption-of-strategic-initiatives)
- Zendesk QA AutoQA: метрика «AQS over time» показывает изменение автоматического балла за выбранный период. — [Zendesk: Understanding the AutoQA dashboard](https://support.zendesk.com/hc/en-us/articles/9019507481242-Understanding-the-AutoQA-dashboard)
- Revenue.io: держать «not assessable» отдельно от «not observed», сохранять версию рубрики, и «Do not switch definitions between baseline and follow-up». — [Revenue.io](https://www.revenue.io/blog/measure-whether-your-sales-coaching-program-is-actually-working)

### Выводы для Analis
- Метрика Analis «доля чатов с ошибкой среди чатов, где ошибка была возможна» по сути совпадает с call-based доской Gong (процент звонков, знаменатель отфильтрован по применимости трекера) и с правилом N/A у Zendesk и Gong. Значит, модель расчёта соответствует отраслевой практике.
- Для агрегации за длинный период платформы не усредняют недельные доли, а пересчитывают по всем единицам за период (среднее по всем оценкам или процент по всем звонкам). Для Analis это значит суммировать k и n по загрузкам, а не усреднять проценты по загрузкам.
- Совет Revenue.io о версии рубрики важен: если меняется промпт или список ошибок, сравнение «до/после» ломается. Стоит хранить версию критериев в каждой загрузке.

### Пробелы
- Скользящие средние (например, 4 недели) и экспоненциальное сглаживание ни в одной документации не найдены.
- Калибровка (сверка оценщиков) у Zendesk и MaestroQA существует, но её связь с трендом агента не изучена в рамках этого поиска.

## 4. Прямое сравнение «до и после коучинга»

### Вывод
Формулировку «до и после коучинга» используют Observe.AI, Cresta и Level AI, но только на маркетинговых страницах, без описания механики. В справке Gong и Zendesk такого режима нет. Методологически сильнее всего материал Revenue.io: сравнение до/после — описательное, а не причинное.

### Найденные факты
- Observe.AI Performance Agent: «Track performance shifts before and after coaching»; «Track behavior change, and see improvement over time»; «Track behavior change across every rep, team, and cohort». Сроки и окна не указаны. — [Observe.AI: Performance Agent](https://www.observe.ai/ai-agents/for-operations/performance-agent)
- Observe.AI (по пересказу CMSWire о запуске AI coaching agents) — отчёт об эффективности коучинга, который отслеживает, улучшились ли целевые навыки со временем. — [CMSWire](https://www.cmswire.com/customer-experience/observeai-launches-ai-coaching-agents-for-contact-centers/)
- Отзыв клиента Observe.AI (QA-аналитик Callzilla): раньше тренды собирали вручную неделю за неделей, теперь есть «snapshot of agent performance and see how it has improved over time». — [Observe.AI: Agent performance & coaching](https://observe.ai/agent-performance-coaching)
- Cresta Coach: отчёты о том, насколько коучинг меняет поведение, и о том, каким супервайзерам нужна помощь. В блоге Cresta сказано, что изменение поведения не следует напрямую за числом сессий. — [Cresta Coach](https://cresta.com/cresta-coach); [Cresta blog](https://cresta.com/blog/more-coaching-sessions-may-actually-be-hurting-your-team-performance)
- Level AI (блог): измерение эффективности коучинга показывает, сдвинула ли сессия целевую метрику. Механика не описана. — [Level AI blog](https://thelevel.ai/blog/how-ai-identifies-coaching-opportunities-in-contact-centers)
- MaestroQA советует измерять, сколько времени проходит до изменения поведения в данных, и искать ускорение по нескольким сессиям. Публичного отчёта «через N дней после сессии» не нашлось. Кейс Aceable: у одного агента QA-балл вырос на 17%, срок не указан (данные вендора). — [MaestroQA: Call center coaching](https://www.maestroqa.com/learning-center-articles/call-center-coaching); [MaestroQA: Aceable](https://www.maestroqa.com/case-study/aceable)
- MaestroQA, по отзыву на G2 (февраль 2026): после ребрендинга в Rippit фокус ушёл от QA. Это непроверенное утверждение из пересказа поисковой системы. — [G2: MaestroQA reviews](https://g2.com/products/maestroqa/reviews?page=2)
- Hyperbound предлагает проверять «Are scores improving post-training?» по реальным звонкам с той же скоркартой, что и в ролевых играх. Отдельного режима «до/после» не описано. — [Hyperbound: verify reps applying training](https://support.hyperbound.ai/articles/6427535289-how-to-verify-that-reps-are-applying-hyperbound-training-in-real-calls)
- Revenue.io: «A baseline helps describe change; it does not establish what would have happened without coaching». Советует показывать базовый период, период после, охват и другие изменения. Сохранять «the baseline and scoring-rubric version». — [Revenue.io](https://www.revenue.io/blog/measure-whether-your-sales-coaching-program-is-actually-working)
- Конференция AmplifAI: «coaching delta» — измеримая разница между метриками до и после коучинга. — [AmplifAI summit](https://learn.amplifai.com/events/ai-cx-virtual-summit/measuring-coaching-effectiveness-intelication)

### Выводы для Analis
- Отрасль формулирует прогресс как разницу между двумя окнами: «до» (базовый уровень) и «после» (свежие данные). Это совпадает с идеей пользователя: выжимка всех прошлых загрузок против последней. Опорная точка у вендоров — событие (сессия коучинга). В Analis такой точкой может стать момент, когда продажник получил отчёт с рекомендациями.
- По Revenue.io, честная подача такая: «было k₁/n₁ → стало k₂/n₂» с показом объёма, без формулировок «благодаря».

### Пробелы
- Скриншотов или описаний того, как именно Observe.AI, Cresta и Level AI рисуют до/после (две колонки, линия с маркером события или что-то ещё), найти не удалось.

## 5. Визуализация трендов по навыкам: спарклайны, тепловые карты, линии, таблицы

### Вывод
Основные форматы: (1) линейный график по неделям или месяцам, одна линия на навык; (2) таблица «люди × навыки» с цветовой заливкой по порогу и строкой среднего сверху; (3) таблица оценок с сортировкой. Спарклайны в найденной документации крупных вендоров не описаны.

### Найденные факты
- Zendesk QA, Category scores over time: «displays the evolution of quality ratings over time (in weeks), by categories». Категории сравниваются между собой, есть фильтр по конкретному агенту. — [Zendesk: Understanding the Reviews dashboard](https://support.zendesk.com/hc/en-us/articles/7043724913690-Understanding-the-Reviews-dashboard-in-Zendesk-QA)
- Zendesk QA, Scores by category: таблица всех агентов с баллами по категориям, сортируется по колонкам. Scores by reviews показывает баллы по разговорам. Ratings and root causes by reviews разбивает каждый разговор по категориям. — [Zendesk: Understanding the Reviews dashboard](https://support.zendesk.com/hc/en-us/articles/7043724913690-Understanding-the-Reviews-dashboard-in-Zendesk-QA)
- Gong Initiative boards: график во времени, «each line represents one of the board's trackers», детализация по дням, неделям или месяцам (месяцы — когда период больше 60 дней). Ниже таблица по командам или людям с цветом ячеек по порогам. — [Gong: Track adoption of strategic initiatives](https://help.gong.io/docs/track-adoption-of-strategic-initiatives)
- Gong Insights > Team > Scorecards: «compare scorecard results across your team». Метрики скоркарт показывают средние баллы по вопросам. — [Gong: All about scorecards](https://help.gong.io/all-about-scorecards)
- Сотрудник Gong (VP GTM Enablement) описывает использование доски для отслеживания методологии MEDDICC: линии тренда и разбивка по командам, «high-level overview of program adoption over time». Пост рекламный. — [Gong blog](https://www.gong.io/blog/gong-on-gong-strategic-enablement-initiatives)
- Hyperbound: вид модуля показывает по каждому продажнику прогресс, лучший балл, число попыток и звонков, с раскрытием по разделам. Это сводка, а не временной ряд. — [Hyperbound: Track performance of a learning module](https://support.hyperbound.ai/articles/2043634929)
- Mindtickle Readiness Index сводит баллы ролевых игр и оценки навыков с данными CRM в одном виде. Временные графики навыков не подтверждены. — [Mindtickle vs Hyperbound](https://www.mindtickle.com/blog/mindtickle-vs-hyperbound-comparison-best-revenue-enablement-platform/)
- Меньшие вендоры, по пересказу поисковой системы (страницы не открывались или вернули 404): у Kickscale есть линия тренда скоркарты по продажнику с фильтром дат, у Revenue.io — график прогресса по продажнику, у Apollo — отслеживание прогресса по оценённым звонкам. — [Kickscale](https://intercom.help/kickscale-gmbh/en/articles/11538519-coaching-view); [Revenue.io scorecard](https://www.revenue.io/ai-generative-scorecard); [Apollo](https://knowledge.apollo.io/hc/en-us/articles/26019805483021)

### Выводы для Analis
- Для одного продажника аналогом таблицы «люди × навыки» становится таблица «навыки × загрузки (или периоды)» с цветом ячейки по порогу. Это близко к тепловой карте и хорошо читается при 5–20 колонках.
- Линейный график «одна линия на навык» у Zendesk и Gong при неделях с 5–10 чатами будет сильно скакать. Платформы решают это укрупнением шага (недели → месяцы) и показом числа оценок, а не сглаживанием.

### Пробелы
- Публичных описаний интерфейса прогресса во времени у Salesloft, Outreach Kaia, Chorus/ZoomInfo, Balto, Allego и Second Nature найти не удалось. Нужна отдельная проверка по их справкам или демо.
- Скриншоты в отзывах G2 не изучались.
