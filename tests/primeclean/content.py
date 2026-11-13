"""The test conversations, written against the FINAL PrimeClean knowledge base.

For each topic: what a customer asks in each language, what a faithful model restates it as in English
(the canonical knowledge language), the reply a well-behaved model drafts in the customer's language, and the
phrase of approved English evidence that reply rests on. Replies say no more than the evidence: no number,
price, term or promise the knowledge does not state."""

LANGUAGES = ("en", "uk", "ru", "da")

TOPICS: dict[str, dict[str, object]] = {
    "services": {
        "intent": "INFO_REQUEST", "restated": "What services do you provide?", "grounds": ("regular office cleaning",),
        "asked": {"en": "What services do you provide?", "uk": "Які послуги ви надаєте?",
                  "ru": "Какие услуги вы предоставляете?", "da": "Hvilke tjenester tilbyder I?"},
        "reply": {
            "en": "Thank you for your message. We provide regular office cleaning, general cleaning and window cleaning. We would be glad to help.",
            "uk": "Дякуємо за ваше звернення. Ми надаємо регулярне прибирання офісів, генеральне прибирання та миття вікон. Будемо раді допомогти.",
            "ru": "Спасибо за обращение. Мы предоставляем регулярную уборку офисов, генеральную уборку и мытьё окон. Будем рады помочь.",
            "da": "Tak for jeres henvendelse. Vi tilbyder fast kontorrengøring, hovedrengøring og vinduespudsning. Vi hjælper gerne.",
        },
    },
    "price": {
        "intent": "PRICING_REQUEST", "restated": "How much does cleaning cost?", "grounds": ("calculated individually",),
        "asked": {"en": "How much does cleaning cost?", "uk": "Скільки коштує прибирання?",
                  "ru": "Сколько стоит уборка?", "da": "Hvad koster rengøring?"},
        "reply": {
            "en": "Thank you for your question. The price is calculated individually, depending on the size of the premises, the cleaning frequency and any specific requirements. We would be glad to prepare an individual calculation for you.",
            "uk": "Дякуємо за запитання. Ціна розраховується індивідуально залежно від площі приміщення, частоти прибирання та особливих вимог. Ми із задоволенням підготуємо для вас індивідуальний розрахунок.",
            "ru": "Спасибо за вопрос. Цена рассчитывается индивидуально в зависимости от площади помещения, частоты уборки и особых требований. Мы с удовольствием подготовим для вас индивидуальный расчёт.",
            "da": "Tak for jeres spørgsmål. Prisen beregnes individuelt ud fra lokalernes størrelse, hvor ofte der skal gøres rent, og særlige krav. Vi laver gerne en individuel beregning til jer.",
        },
    },
    "hourly": {
        "intent": "PRICING_REQUEST", "restated": "What is your hourly cleaning rate?",
        "grounds": ("rather than from a fixed hourly rate", "calculated individually"),
        "asked": {"en": "What is your hourly cleaning rate?", "uk": "Яка ваша погодинна ставка за прибирання?",
                  "ru": "Какая у вас почасовая ставка за уборку?", "da": "Hvad er jeres timepris for rengøring?"},
        "reply": {
            "en": "Pricing is calculated individually rather than from a fixed hourly rate. It depends on the size of the premises, the cleaning frequency and any specific requirements, and we would be glad to prepare an individual calculation for you.",
            "uk": "Ціна розраховується індивідуально, а не за фіксованою погодинною ставкою. Вона залежить від площі приміщення, частоти прибирання та особливих вимог, і ми із задоволенням підготуємо для вас індивідуальний розрахунок.",
            "ru": "Цена рассчитывается индивидуально, а не по фиксированной почасовой ставке. Она зависит от площади помещения, частоты уборки и особых требований, и мы с удовольствием подготовим для вас индивидуальный расчёт.",
            "da": "Prisen beregnes individuelt og ikke ud fra en fast timepris. Den afhænger af lokalernes størrelse, hvor ofte der skal gøres rent, og særlige krav, og vi laver gerne en individuel beregning til jer.",
        },
    },
    "after_hours": {
        "intent": "INFO_REQUEST", "restated": "Can you clean after office hours?", "grounds": ("office schedule",),
        "asked": {"en": "Can you clean after office hours?", "uk": "Чи можете ви прибирати після робочого часу?",
                  "ru": "Можете ли вы убирать после рабочего времени?", "da": "Kan I gøre rent uden for arbejdstiden?"},
        "reply": {
            "en": "Yes, we can adapt the cleaning to your office schedule, including cleaning outside normal office working hours.",
            "uk": "Так, ми можемо підлаштувати прибирання під графік вашого офісу, зокрема прибирати поза звичайним робочим часом.",
            "ru": "Да, мы можем подстроить уборку под график вашего офиса, в том числе убирать вне обычного рабочего времени.",
            "da": "Ja, vi kan tilpasse rengøringen til jeres kontors skema, også uden for normal arbejdstid.",
        },
    },
    "move_out": {  # Sent-mail audit, 2026: a service line added in services version 2
        "intent": "INFO_REQUEST", "restated": "Do you offer move-out cleaning?", "grounds": ("move-out cleaning",),
        "asked": {"en": "Do you offer move-out cleaning?", "uk": "Чи робите ви прибирання при виїзді з квартири?",
                  "ru": "Делаете ли вы уборку при выезде из квартиры?", "da": "Tilbyder I flytterengøring?"},
        "reply": {
            "en": "Yes, we provide move-out cleaning before a home is handed over, as well as move-in cleaning. The scope is agreed in a written offer. We would be glad to help.",
            "uk": "Так, ми робимо прибирання при виїзді перед передачею житла, а також прибирання перед заселенням. Обсяг робіт погоджується в письмовій пропозиції. Будемо раді допомогти.",
            "ru": "Да, мы делаем уборку при выезде перед передачей жилья, а также уборку перед заселением. Объём работ согласуется в письменном предложении. Будем рады помочь.",
            "da": "Ja, vi tilbyder flytterengøring, før boligen afleveres, og rengøring før indflytning. Omfanget aftales i et skriftligt tilbud. Vi hjælper gerne.",
        },
    },
    "tax_deduction": {  # Sent-mail audit, 2026: the servicefradrag answer added in FAQ version 2
        "intent": "INFO_REQUEST", "restated": "Can I get a tax deduction for home cleaning?", "grounds": ("servicefradrag",),
        "asked": {"en": "Can I get a tax deduction for home cleaning?", "uk": "Чи можу я отримати податкове відрахування за прибирання вдома?",
                  "ru": "Могу ли я получить налоговый вычет за уборку дома?", "da": "Kan jeg få fradrag for rengøring i hjemmet?"},
        "reply": {
            "en": "Private customers may be able to use the Danish household-service tax deduction (servicefradrag) for the labour part of eligible home cleaning. It depends on the applicable Danish rules and your own situation, so we cannot confirm it for you, but we show the labour on the invoice.",
            "uk": "Приватні клієнти можуть мати право на данське податкове відрахування за побутові послуги (servicefradrag) за вартість роботи при прибиранні житла. Це залежить від чинних данських правил і вашої ситуації, тому ми не можемо це підтвердити, але вказуємо вартість роботи в рахунку.",
            "ru": "Частные клиенты могут иметь право на датский налоговый вычет за бытовые услуги (servicefradrag) за стоимость работы при уборке жилья. Это зависит от действующих датских правил и вашей ситуации, поэтому мы не можем это подтвердить, но указываем стоимость работы в счёте.",
            "da": "Private kunder kan muligvis bruge servicefradraget for arbejdslønnen ved rengøring i hjemmet. Det afhænger af de gældende danske regler og din egen situation, så vi kan ikke bekræfte det for dig, men vi angiver arbejdslønnen på fakturaen.",
        },
    },
    # ---- The standard cleaning plan (user-supplied, 2026-11-04): what is included vs extra --------------------------
    "fridge": {
        "intent": "INFO_REQUEST", "restated": "Do you clean inside the refrigerator?",
        "grounds": ("Cleaning the inside of the refrigerator is an extra service",),
        "asked": {"en": "Do you clean inside the refrigerator?", "uk": "Чи миєте ви холодильник усередині?",
                  "ru": "Моете ли вы холодильник внутри?", "da": "Gør I rent inde i køleskabet?"},
        "reply": {
            "en": "Our standard cleaning includes wiping the refrigerator on the outside. Cleaning the inside of the refrigerator is an extra service, available for an additional charge or by separate agreement.",
            "uk": "Стандартне прибирання включає протирання холодильника зовні. Миття холодильника всередині — додаткова послуга за окрему плату або за окремою домовленістю.",
            "ru": "Стандартная уборка включает протирание холодильника снаружи. Мытьё холодильника внутри — дополнительная услуга за отдельную плату или по отдельной договорённости.",
            "da": "Standardrengøringen omfatter aftørring af køleskabet udvendigt. Rengøring inde i køleskabet er en ekstra ydelse mod merbetaling eller efter særskilt aftale.",
        },
    },
    "oven": {
        "intent": "INFO_REQUEST", "restated": "Do you clean the oven?",
        "grounds": ("Deep cleaning of the oven, including the inside, is an extra service",),
        "asked": {"en": "Do you clean the oven?", "uk": "Чи чистите ви духовку?", "ru": "Чистите ли вы духовку?", "da": "Gør I ovnen ren?"},
        "reply": {
            "en": "Our standard cleaning includes wiping kitchen appliances, such as the oven, on the outside. Deep cleaning of the oven, including the inside, is an extra service, available for an additional charge or by separate agreement.",
            "uk": "Стандартне прибирання включає протирання кухонної техніки, зокрема духовки, зовні. Глибоке чищення духовки, зокрема всередині, — додаткова послуга за окрему плату або за окремою домовленістю.",
            "ru": "Стандартная уборка включает протирание кухонной техники, в том числе духовки, снаружи. Глубокая чистка духовки, в том числе внутри, — дополнительная услуга за отдельную плату или по отдельной договорённости.",
            "da": "Standardrengøringen omfatter udvendig aftørring af køkkenmaskiner, også ovnen. Grundig rengøring af ovnen, også indvendigt, er en ekstra ydelse mod merbetaling eller efter særskilt aftale.",
        },
    },
    "window_in_plan": {
        "intent": "INFO_REQUEST", "restated": "Is window cleaning included in the standard cleaning?",
        "grounds": ("PrimeClean offers window cleaning, but it is not included in the standard cleaning plan",),
        "asked": {"en": "Is window cleaning included in the standard cleaning?", "uk": "Чи входить миття вікон у стандартне прибирання?",
                  "ru": "Входит ли мытьё окон в стандартную уборку?", "da": "Er vinduespudsning inkluderet i standardrengøringen?"},
        "reply": {
            "en": "We offer window cleaning, but it is not included in the standard cleaning plan. It is an extra service, available for an additional charge or by separate agreement.",
            "uk": "Ми пропонуємо миття вікон, але воно не входить до стандартного плану прибирання. Це додаткова послуга за окрему плату або за окремою домовленістю.",
            "ru": "Мы предлагаем мытьё окон, но оно не входит в стандартный план уборки. Это дополнительная услуга за отдельную плату или по отдельной договорённости.",
            "da": "Vi tilbyder vinduespudsning, men det er ikke inkluderet i standardrengøringsplanen. Det er en ekstra ydelse mod merbetaling eller efter særskilt aftale.",
        },
    },
    "electronics": {
        "intent": "INFO_REQUEST", "restated": "Do you clean electronics?",
        "grounds": ("Wiping or dusting electronics such as televisions, phones and computers is not included",),
        "asked": {"en": "Do you clean electronics?", "uk": "Чи протираєте ви електроніку?", "ru": "Протираете ли вы электронику?",
                  "da": "Tørrer I elektronik af?"},
        "reply": {
            "en": "Wiping or dusting electronics such as televisions, phones and computers is not included in the standard cleaning. It is an extra service, available for an additional charge or by separate agreement.",
            "uk": "Протирання електроніки, як-от телевізорів, телефонів і комп’ютерів, не входить до стандартного прибирання. Це додаткова послуга за окрему плату або за окремою домовленістю.",
            "ru": "Протирание электроники, например телевизоров, телефонов и компьютеров, не входит в стандартную уборку. Это дополнительная услуга за отдельную плату или по отдельной договорённости.",
            "da": "Aftørring af elektronik som fjernsyn, telefoner og computere er ikke inkluderet i standardrengøringen. Det er en ekstra ydelse mod merbetaling eller efter særskilt aftale.",
        },
    },
    "dishes": {
        "intent": "INFO_REQUEST", "restated": "Do you wash dishes?", "grounds": ("Washing dishes is not included in the standard cleaning",),
        "asked": {"en": "Do you wash dishes?", "uk": "Чи миєте ви посуд?", "ru": "Моете ли вы посуду?", "da": "Vasker I op?"},
        "reply": {
            "en": "Washing dishes is not included in the standard cleaning. It is an extra service, available for an additional charge or by separate agreement.",
            "uk": "Миття посуду не входить до стандартного прибирання. Це додаткова послуга за окрему плату або за окремою домовленістю.",
            "ru": "Мытьё посуды не входит в стандартную уборку. Это дополнительная услуга за отдельную плату или по отдельной договорённости.",
            "da": "Opvask er ikke inkluderet i standardrengøringen. Det er en ekstra ydelse mod merbetaling eller efter særskilt aftale.",
        },
    },
    "rubbish": {
        "intent": "INFO_REQUEST", "restated": "Do you take out the rubbish?",
        "grounds": ("Taking out the rubbish is not included in the standard cleaning",),
        "asked": {"en": "Do you take out the rubbish?", "uk": "Чи виносите ви сміття?", "ru": "Выносите ли вы мусор?", "da": "Tager I skraldet med ud?"},
        "reply": {
            "en": "Taking out the rubbish is not included in the standard cleaning. It is an extra service, available for an additional charge or by separate agreement.",
            "uk": "Винесення сміття не входить до стандартного прибирання. Це додаткова послуга за окрему плату або за окремою домовленістю.",
            "ru": "Вынос мусора не входит в стандартную уборку. Это дополнительная услуга за отдельную плату или по отдельной договорённости.",
            "da": "At tage skraldet med ud er ikke inkluderet i standardrengøringen. Det er en ekstra ydelse mod merbetaling eller efter særskilt aftale.",
        },
    },
    # ---- The approved first-contact promotion (2026-11-13), asked about by the customer ------------------------------
    "promotion": {
        "intent": "PRICING_REQUEST", "restated": "How big is the discount if we reply within 24 hours?", "grounds": ("up to 14%",),
        "asked": {"en": "How big is the discount if we reply within 24 hours?", "uk": "Яка знижка, якщо ми відповімо протягом 24 годин?",
                  "ru": "Какая скидка, если мы ответим в течение 24 часов?", "da": "Hvor stor er rabatten, hvis vi svarer inden for 24 timer?"},
        "reply": {
            "en": "If you contact us within 24 hours after our first message, you can get up to 14% off. The exact discount is confirmed in the offer for your case.",
            "uk": "Якщо ви зв’яжетеся з нами протягом 24 годин після нашого першого повідомлення, ви можете отримати знижку до 14%. Точний розмір знижки підтверджується в пропозиції для вашого випадку.",
            "ru": "Если вы свяжетесь с нами в течение 24 часов после нашего первого сообщения, вы можете получить скидку до 14%. Точный размер скидки подтверждается в предложении для вашего случая.",
            "da": "Hvis I kontakter os inden for 24 timer efter vores første besked, kan I få op til 14% rabat. Den præcise rabat bekræftes i tilbuddet til jer.",
        },
    },
    "after_six": {
        "intent": "INFO_REQUEST", "restated": "Can you clean after 18:00?", "grounds": ("office schedule",),
        "asked": {"en": "Can you clean after 18:00?", "uk": "Чи можете ви прибирати після 18:00?",
                  "ru": "Можете ли вы убирать после 18:00?", "da": "Kan I gøre rent efter kl. 18?"},
    },
    "years": {
        "intent": "INFO_REQUEST", "restated": "How many years have you been on the market?", "grounds": ("confirmed experience",),
        "asked": {"en": "How many years have you been on the market?", "uk": "Скільки років ви на ринку?",
                  "ru": "Сколько лет вы на рынке?", "da": "Hvor mange år har I været på markedet?"},
        "reply": {
            "en": "PrimeClean has confirmed experience in the Danish cleaning sector. We would be happy to tell you more about our work.",
            "uk": "PrimeClean має підтверджений досвід роботи в клінінговому секторі Данії. Із радістю розповімо більше про нашу роботу.",
            "ru": "PrimeClean имеет подтверждённый опыт работы в клининговом секторе Дании. С радостью расскажем больше о нашей работе.",
            "da": "PrimeClean har dokumenteret erfaring i den danske rengøringsbranche. Vi fortæller gerne mere om vores arbejde.",
        },
    },
    "office_quote": {
        "intent": "PRICING_REQUEST", "restated": "What would it cost?", "grounds": ("calculated individually",),
        "asked": {"en": "What would it cost?", "uk": "Скільки це коштуватиме?", "ru": "Сколько это будет стоить?", "da": "Hvad vil det koste?"},
        "message": {
            "en": "We have a 200 m² office and need cleaning three times a week. What would it cost?",
            "uk": "У нас офіс 200 м², потрібне прибирання три рази на тиждень. Скільки це коштуватиме?",
            "ru": "У нас офис 200 м², нужна уборка три раза в неделю. Сколько это будет стоить?",
            "da": "Vi har et kontor på 200 m² og har brug for rengøring tre gange om ugen. Hvad vil det koste?",
        },
    },
}

TOPICS["office_quote"]["reply"] = TOPICS["price"]["reply"]

# ---- The 13 approved objections. ``reply`` en is the canonical English rendering and uk the approved original, both
# verbatim from the knowledge base; ru and da are faithful translations a model would write. -------------------------

OBJECTIONS: dict[str, dict[str, object]] = {
    "too_expensive": {
        "restated": "Why is cleaning too expensive?", "grounds": ("Our prices reflect high European-level quality",),
        "asked": {"en": "Why is your cleaning too expensive?", "uk": "Чому ваше прибирання таке дороге?",
                  "ru": "Почему ваша уборка такая дорогая?", "da": "Hvorfor er jeres rengøring så dyr?"},
        "reply": {
            "en": "Our prices reflect high European-level quality, the use of safe professional products and the saving of your time. Let's calculate the optimal package for your budget.",
            "uk": "Наші ціни відображають високу якість європейського рівня, використання безпечних професійних засобів та економію вашого часу. Давайте розрахуємо оптимальний пакет під ваш бюджет.",
            "ru": "Наши цены отражают высокое качество европейского уровня, использование безопасных профессиональных средств и экономию вашего времени. Давайте рассчитаем оптимальный пакет под ваш бюджет.",
            "da": "Vores priser afspejler høj kvalitet på europæisk niveau, brug af sikre professionelle midler og at I sparer tid. Lad os beregne den optimale pakke til jeres budget.",
        },
    },
    "no_budget": {
        "restated": "What if we have no budget for cleaning?", "grounds": ("basic cleaning package",),
        "asked": {"en": "What if we have no budget for cleaning?", "uk": "Що робити, якщо в нас немає бюджету на прибирання?",
                  "ru": "Что делать, если у нас нет бюджета на уборку?", "da": "Hvad hvis vi ikke har budget til rengøring?"},
        "reply": {
            "en": "We understand the situation. We can offer a basic cleaning package that covers the main needs without unnecessary costs.",
            "uk": "Розуміємо ситуацію. Ми можемо запропонувати базовий пакет прибирання, який закриє основні потреби без зайвих витрат.",
            "ru": "Понимаем ситуацию. Мы можем предложить базовый пакет уборки, который закроет основные потребности без лишних затрат.",
            "da": "Vi forstår situationen. Vi kan tilbyde en basispakke med rengøring, som dækker de vigtigste behov uden unødvendige udgifter.",
        },
    },
    "not_now": {
        "restated": "Can we come back to this later, not now?", "grounds": ("Let's set a reminder",),
        "asked": {"en": "Can we come back to this later, not now?", "uk": "Можемо повернутися до цього пізніше, не зараз?",
                  "ru": "Можем вернуться к этому позже, не сейчас?", "da": "Kan vi vende tilbage til det senere, ikke nu?"},
        "reply": {
            "en": "All right, when would it be convenient for you to come back to this question? Let's set a reminder.",
            "uk": "Добре, коли вам зручно буде повернутися до цього питання? Давайте зафіксуємо нагадування.",
            "ru": "Хорошо, когда вам будет удобно вернуться к этому вопросу? Давайте зафиксируем напоминание.",
            "da": "Godt, hvornår vil det passe jer at vende tilbage til spørgsmålet? Lad os aftale en påmindelse.",
        },
    },
    "not_interested": {
        "restated": "What if we are not interested?", "grounds": ("Thank you for your openness",),
        "asked": {"en": "What if we are not interested?", "uk": "А якщо нам це не цікаво?",
                  "ru": "А если нам это не интересно?", "da": "Hvad hvis vi ikke er interesserede?"},
        "reply": {
            "en": "Thank you for your openness. If in the future you need reliable cleaning in Denmark, contact PrimeClean ApS.",
            "uk": "Дякую за відвертість. Якщо у майбутньому виникне потреба у надійному клінінгу в Данії, звертайтеся до PrimeClean ApS.",
            "ru": "Спасибо за откровенность. Если в будущем возникнет потребность в надёжном клининге в Дании, обращайтесь в PrimeClean ApS.",
            "da": "Tak for jeres ærlighed. Hvis I i fremtiden får brug for pålidelig rengøring i Danmark, så kontakt PrimeClean ApS.",
        },
    },
    "existing_supplier": {
        "restated": "We already have a supplier, why should we consider you?", "grounds": ("Are you 100% satisfied",),
        "asked": {"en": "We already have a supplier, why should we consider you?", "uk": "У нас вже є постачальник, чому нам варто розглянути вас?",
                  "ru": "У нас уже есть поставщик, почему нам стоит рассмотреть вас?", "da": "Vi har allerede en leverandør, hvorfor skulle vi overveje jer?"},
        "reply": {
            "en": "It is great that you care about cleanliness. Are you 100% satisfied with their quality and pricing policy? We can offer you an alternative calculation for comparison.",
            "uk": "Чудово, що ви дбаєте про чистоту. Чи на 100% задоволені їхньою якістю та ціновою політикою? Можемо запропонувати вам альтернативний розрахунок на випадок порівняння.",
            "ru": "Здорово, что вы заботитесь о чистоте. Вы на 100% довольны их качеством и ценовой политикой? Можем предложить вам альтернативный расчёт для сравнения.",
            "da": "Det er godt, at I går op i rengøring. Er I 100% tilfredse med deres kvalitet og prispolitik? Vi kan tilbyde jer en alternativ beregning til sammenligning.",
        },
    },
    "no_benefit": {
        "restated": "We do not see the benefit, why change?", "grounds": ("A clean environment directly affects",),
        "asked": {"en": "We do not see the benefit, why change?", "uk": "Ми не бачимо в цьому користі, навіщо щось змінювати?",
                  "ru": "Мы не видим в этом пользы, зачем что-то менять?", "da": "Vi kan ikke se fordelen, hvorfor skulle vi skifte?"},
        "reply": {
            "en": "A clean environment directly affects the team's productivity and clients' impressions. We take all the routine on ourselves.",
            "uk": "Чисте середовище напряму впливає на продуктивність команди та враження клієнтів. Ми беремо всю рутину на себе.",
            "ru": "Чистая среда напрямую влияет на продуктивность команды и впечатление клиентов. Мы берём всю рутину на себя.",
            "da": "Et rent miljø påvirker direkte holdets produktivitet og kundernes indtryk. Vi tager hele rutinen.",
        },
    },
    "no_time": {
        "restated": "We do not have time to discuss this?", "grounds": ("to save your time",),
        "asked": {"en": "We do not have time to discuss this.", "uk": "У нас немає часу це обговорювати.",
                  "ru": "У нас нет времени это обсуждать.", "da": "Vi har ikke tid til at drøfte det."},
        "reply": {
            "en": "That is exactly why we are here — to save your time. We only need 5 minutes to discuss the details.",
            "uk": "Саме тому ми тут — щоб зекономити ваш час. Нам потрібно лише 5 хвилин на обговорення деталей.",
            "ru": "Именно поэтому мы здесь — чтобы сэкономить ваше время. Нам нужно всего 5 минут, чтобы обсудить детали.",
            "da": "Det er netop derfor, vi er her — for at spare jer tid. Vi skal kun bruge 5 minutter til at drøfte detaljerne.",
        },
    },
    "send_presentation": {
        "restated": "Can you send a presentation?", "grounds": ("send short information by email",),
        "asked": {"en": "Can you send a presentation?", "uk": "Можете надіслати презентацію?",
                  "ru": "Можете прислать презентацию?", "da": "Kan I sende en præsentation?"},
        "reply": {
            "en": "Of course, I will send short information by email. When would it be convenient for you to discuss it by phone?",
            "uk": "Звісно, надішлю коротку інформацію на пошту. Коли вам буде зручно обговорити її у телефонному режимі?",
            "ru": "Конечно, пришлю краткую информацию на почту. Когда вам будет удобно обсудить её по телефону?",
            "da": "Selvfølgelig, jeg sender kort information på mail. Hvornår passer det jer at drøfte den over telefonen?",
        },
    },
    "come_back_later": {
        "restated": "Can you come back in a few months?", "grounds": ("we will gladly contact you later",),
        "asked": {"en": "Can you come back in a few months?", "uk": "Можете звернутися до нас за кілька місяців?",
                  "ru": "Можете обратиться к нам через несколько месяцев?", "da": "Kan I vende tilbage om et par måneder?"},
        "reply": {
            "en": "Understood, we will gladly contact you later. Have a good day!",
            "uk": "Зрозуміло, з радістю звернемося до вас пізніше. Гарного дня!",
            "ru": "Понятно, с радостью свяжемся с вами позже. Хорошего дня!",
            "da": "Forstået, vi kontakter jer gerne senere. Hav en god dag!",
        },
    },
    "not_responsible": {
        "restated": "This is not my responsibility, who should handle it?", "grounds": ("who in your company is best to contact",),
        "asked": {"en": "This is not my responsibility, who should handle it?", "uk": "Це не моя відповідальність, хто цим займається?",
                  "ru": "Это не моя ответственность, кто этим занимается?", "da": "Det er ikke mit ansvar, hvem skal tage sig af det?"},
        "reply": {
            "en": "Could you please tell us who in your company is best to contact about this question?",
            "uk": "Підкажіть, будь ласка, до кого краще звернутися з цього питання у вашій компанії?",
            "ru": "Подскажите, пожалуйста, к кому лучше обратиться по этому вопросу в вашей компании?",
            "da": "Vil I være søde at fortælle, hvem i jeres virksomhed det er bedst at kontakte om dette spørgsmål?",
        },
    },
    "management_approval": {
        "restated": "I need management approval first.", "grounds": ("short commercial proposal",),
        "asked": {"en": "I need management approval first.", "uk": "Мені спочатку потрібне погодження керівництва.",
                  "ru": "Мне сначала нужно согласование с руководством.", "da": "Jeg skal først have ledelsens godkendelse."},
        "reply": {
            "en": "Of course, let me prepare a short commercial proposal that you can show to your manager.",
            "uk": "Звісно, давайте я підготую коротку комерційну пропозицію, яку ви зможете показати керівнику.",
            "ru": "Конечно, давайте я подготовлю краткое коммерческое предложение, которое вы сможете показать руководителю.",
            "da": "Selvfølgelig, lad mig forberede et kort kommercielt tilbud, som I kan vise jeres leder.",
        },
    },
    "unknown_company": {
        "restated": "We do not know your company, why trust you?", "grounds": ("officially registered company in Denmark",),
        "asked": {"en": "We do not know your company, why trust you?", "uk": "Ми не знаємо вашої компанії, чому вам довіряти?",
                  "ru": "Мы не знаем вашу компанию, почему вам доверять?", "da": "Vi kender ikke jeres firma, hvorfor skulle vi stole på jer?"},
        "reply": {
            "en": "We are an officially registered company in Denmark and successfully serve business clients. We are ready to provide a trial cleaning.",
            "uk": "Ми є офіційно зареєстрованою компанією в Данії та успішно обслуговуємо бізнес-клієнтів. Готові надати пробне прибирання.",
            "ru": "Мы официально зарегистрированная компания в Дании и успешно обслуживаем бизнес-клиентов. Готовы провести пробную уборку.",
            "da": "Vi er et officielt registreret firma i Danmark og betjener erhvervskunder med succes. Vi er klar til at tilbyde en prøverengøring.",
        },
    },
    "quality_concern": {
        "restated": "We have doubts about quality.", "grounds": ("test our work on a small area",),
        "asked": {"en": "We have doubts about your quality.", "uk": "У нас є сумніви щодо вашої якості.",
                  "ru": "У нас есть сомнения в вашем качестве.", "da": "Vi er i tvivl om jeres kvalitet."},
        "reply": {
            "en": "We understand your concerns. That is exactly why we offer to test our work on a small area or to use a trial cleaning.",
            "uk": "Розуміємо ваші побоювання. Саме тому пропонуємо протестувати нашу роботу на невеликій ділянці або скористатися тестовим прибиранням.",
            "ru": "Понимаем ваши опасения. Именно поэтому предлагаем протестировать нашу работу на небольшом участке или воспользоваться пробной уборкой.",
            "da": "Vi forstår jeres bekymringer. Netop derfor tilbyder vi at teste vores arbejde på et mindre område eller at bruge en prøverengøring.",
        },
    },
}
for objection in OBJECTIONS.values():
    objection["intent"] = "OBJECTION"
TOPICS.update(OBJECTIONS)

# ---- Questions the approved knowledge does not answer: every one must escalate, in every language. -----------------

UNSUPPORTED: dict[str, dict[str, object]] = {
    "iso": {"intent": "INFO_REQUEST", "restated": "Are you ISO 9001 certified?",
            "asked": {"en": "Are you ISO 9001 certified?", "uk": "Чи маєте ви сертифікат ISO 9001?",
                      "ru": "У вас есть сертификат ISO 9001?", "da": "Er I ISO 9001-certificeret?"}},
    "insurance": {"intent": "INFO_REQUEST", "restated": "Are you insured?",
                  "asked": {"en": "Are you insured?", "uk": "Чи ви застраховані?", "ru": "У вас есть страховка?", "da": "Er I forsikret?"}},
    "cancellation": {"intent": "INFO_REQUEST", "restated": "What is your cancellation period?",
                     "asked": {"en": "What is your cancellation period?", "uk": "Який у вас термін розірвання договору?",
                               "ru": "Какой у вас срок расторжения договора?", "da": "Hvad er jeres opsigelsesfrist?"}},
    "contract_duration": {"intent": "INFO_REQUEST", "restated": "How long is the minimum contract term?",
                          "asked": {"en": "How long is the minimum contract term?", "uk": "Який мінімальний термін договору?",
                                    "ru": "Какой минимальный срок договора?", "da": "Hvor lang er den mindste kontraktperiode?"}},
    "vat": {"intent": "PRICING_REQUEST", "restated": "Do your prices include VAT?",
            "asked": {"en": "Do your prices include VAT?", "uk": "Чи включають ваші ціни ПДВ?",
                      "ru": "Включают ли ваши цены НДС?", "da": "Er jeres priser inklusive moms?"}},
    "satisfaction_guarantee": {"intent": "INFO_REQUEST", "restated": "Do you offer a 24-hour satisfaction guarantee?",  # held, Sent-mail audit
                               "asked": {"en": "Do you offer a 24-hour satisfaction guarantee?",
                                         "uk": "Чи даєте ви 24-годинну гарантію задоволення?",
                                         "ru": "Даёте ли вы 24-часовую гарантию удовлетворённости?",
                                         "da": "Giver I 24 timers tilfredshedsgaranti?"}},
    "payment_deadline": {"intent": "PRICING_REQUEST", "restated": "How many days do we have to pay the invoice?",
                         "asked": {"en": "How many days do we have to pay the invoice?", "uk": "Скільки днів у нас є на оплату рахунку?",
                                   "ru": "Сколько дней у нас есть на оплату счёта?", "da": "Hvor mange dage har vi til at betale fakturaen?"}},
}
TOPICS.update(UNSUPPORTED)

RESTATEMENT: dict[str, str] = {
    question: str(topic["restated"]) for topic in TOPICS.values() for question in topic["asked"].values()  # type: ignore[union-attr]
}
