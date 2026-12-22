"""Source-owned disclosure text projection for D1, never a policy authority.

POLICIES in ai_consent remains the only authority. This source candidate
projects the existing R1/R2 Training texts and the founder-content-approved
(2026-11-12) Coach, Nutrition plan, Pump Check and QR Menu texts. Founder
content approval is not legal counsel sign-off. Production deployment and
activation remain separate. Environment and request values cannot publish
text or qualify a policy.
"""
from hashlib import sha256
from types import MappingProxyType

from app.services import ai_consent


# (version, locale) -> exact, reviewed UTF-8 text, without newline normalization.
PUBLISHED_TEXTS = MappingProxyType({
    ('d1-closure01-training-candidate', 'en'): (
        'Allow AxisAI to send the information needed to create your AI training plan to '
        'Amazon Web Services’ (AWS) Amazon Bedrock service for processing using Claude models'
        ' developed by Anthropic? This includes your goal and fitness level, age and weight, '
        'requested frequency, equipment, focus, duration and training/cardio preferences, '
        'relevant injury or health constraints and derived movement restrictions, risk flags,'
        ' and bounded recovery/progression guidance. These facts can include health-related '
        'information. Repairs or retries needed to produce a valid plan may send this '
        'information again to an authorized model.\n'
        '\n'
        'This permission covers training-plan generation only. It does not permit Coach '
        'conversation, nutrition-plan generation, photo analysis or optional AI Memory. '
        'Reading your existing plan or logging a workout does not itself grant AI permission.'
        ' You can decline and continue available workout logging, ordinary progress tracking '
        'and other non-AI features; a non-AI general plan is available only where enabled in '
        'the released app.\n'
        '\n'
        'Withdraw training-plan permission in Settings → AI sharing permissions → Training. '
        'Confirmed withdrawal blocks new authorized processing and pending protected plan '
        'publication or confirmation under the old permission. Already-transmitted requests '
        'cannot be recalled. Existing saved plans and training records are not deleted by '
        'withdrawal; account deletion is separate in Settings. AI plans may be unsuitable or '
        'wrong. This is general fitness guidance, not medical advice or a guarantee of safety'
        ' or results. Stop if you feel unwell and seek appropriate professional advice. AI-'
        'generated content may be inaccurate, incomplete, misleading or out of date. Check '
        'important information independently before relying on it.\n'
        '\n'
        'For this operation, information is received by AWS’s Amazon Bedrock service; content'
        ' is not sent directly to Anthropic. Processing may take place outside Türkiye in one'
        ' of the AWS EU Regions listed in section 5 of the Privacy Notice. See section 5 for '
        'recipients and processing locations, section 9 for the international-transfer '
        'arrangement, section 10 for retention and deletion of records and provider copies, '
        'and section 11 for your rights. You can read this information before deciding: '
        'https://www.axisaiapp.com/privacy. This permission covers only the operation '
        'described above; it does not authorize other AI features or the use of data outside '
        'their permitted scope.\n'
    ),
    ('d1-closure01-training-candidate', 'tr'): (
        "AxisAI'ın AI antrenman planınızı oluşturmak için gereken bilgileri Amazon Web "
        'Services’in (AWS) Amazon Bedrock hizmetine, Anthropic tarafından geliştirilen Claude'
        ' modelleriyle işlenmek üzere göndermesine izin veriyor musunuz? Hedefiniz ve fitness'
        ' düzeyiniz, yaşınız ve kilonuz, istediğiniz sıklık, ekipman, odak, süre ve '
        'antrenman/kardiyo tercihleri; ilgili sakatlık veya sağlık kısıtları ve bunlardan '
        'çıkarılan hareket sınırlamaları, risk işaretleri ve sınırlı toparlanma/ilerleme '
        'rehberliği bu kapsamdadır. Bunlar sağlıkla ilgili bilgiler içerebilir. Geçerli bir '
        'plan üretmek için gereken düzeltme veya yeniden denemelerde bu bilgiler yetkili bir '
        'modele tekrar gönderilebilir.\n'
        '\n'
        'Bu izin yalnızca antrenman planı oluşturmayı kapsar. Koç konuşmasını, beslenme planı'
        " oluşturmayı, fotoğraf analizini veya isteğe bağlı AI Hafıza'yı kapsamaz. Mevcut "
        'planı görüntülemek veya antrenman kaydetmek AI izni vermez. İzin vermeden '
        'kullanılabilir antrenman kaydı, olağan ilerleme takibi ve diğer AI dışı özellikleri '
        'kullanabilirsiniz; AI dışı genel plan yalnızca yayımlanan uygulamada etkinse '
        'kullanılabilir.\n'
        '\n'
        'Antrenman planı iznini Ayarlar → Yapay zekâ paylaşım izinleri → Antrenman yolundan '
        'geri çekebilirsiniz. Onaylanan geri çekme, eski izne dayalı yeni yetkili işlemeyi ve'
        ' bekleyen korumalı planın yayımlanmasını veya onaylanmasını engeller. Önceden '
        'gönderilen istekler geri çağrılamaz. İzni geri çekmek kayıtlı planları ve antrenman '
        "kayıtlarını silmez; hesap silme Ayarlar'da ayrı bir işlemdir. AI planları size uygun"
        ' olmayabilir veya hatalı olabilir. Genel fitness rehberliği sunar; tıbbi tavsiye, '
        'güvenlik veya sonuç garantisi değildir. Kendinizi kötü hissederseniz durun ve uygun '
        'bir uzmana danışın. Yapay zekâ tarafından üretilen içerik hatalı, eksik, yanıltıcı '
        'veya güncel olmayabilir. Önemli bilgilere güvenmeden önce bağımsız olarak '
        'doğrulayın.\n'
        '\n'
        'Bu işlemde bilgilerin alıcısı AWS’nin Amazon Bedrock hizmetidir; içerik doğrudan '
        'Anthropic’e gönderilmez. İşleme, Türkiye dışında, Gizlilik ve Aydınlatma Metni’nin '
        '5. bölümünde listelenen AWS AB bölgelerinden birinde gerçekleşebilir. Alıcılar ve '
        'işleme yerleri için 5. bölüme, yurt dışı aktarım düzenlemesi için 9. bölüme, '
        'kayıtların ve sağlayıcı kopyalarının saklanması ve silinmesi için 10. bölüme, '
        'haklarınız için 11. bölüme bakın. Bu bilgileri karar vermeden önce okuyabilirsiniz: '
        'https://www.axisaiapp.com/privacy. Bu izin yalnızca yukarıda açıklanan işlem '
        'içindir; diğer yapay zekâ özelliklerini veya onların kullanamadığı verileri kullanma'
        ' izni vermez.\n'
    ),
    ('d1-closure02-coach-candidate-r2', 'en'): (
        'Allow AxisAI to send the information needed to answer your Coach messages to Amazon '
        'Web Services’ (AWS) Amazon Bedrock service for processing using Claude models '
        'developed by Anthropic? This includes your messages and recent conversation and the '
        'account information relevant to them: your preferences and goals, training history and '
        'current workout, nutrition activity and targets, body measurements, recovery ratings, '
        'injury or health limitations, the results of actions Coach performs for you, and an '
        'image only where the released app lets you share one with Coach. These facts can '
        'include health-related information. When you ask, Coach can read your records, '
        'estimate a food you describe, review a shared image where that is available, and '
        'prepare a meal or workout log that is saved only after you confirm it. Retries needed '
        'to produce a valid answer may send this information again to an authorized model.\n\n'
        'This permission covers Coach conversation only, including the food estimates and image '
        'review Coach performs inside a conversation. It does not permit training-plan or '
        'nutrition-plan generation, Pump Check, QR Menu analysis or optional AI Memory. Opening '
        'Coach or reading earlier messages does not itself grant AI permission. You can decline '
        'and continue workout and food logging, ordinary progress tracking and other features '
        'that do not need Coach.\n\nWithdraw Coach permission in Settings → AI sharing '
        'permissions → Coach. Confirmed withdrawal blocks new authorized Coach processing and '
        'any pending Coach action under the old permission. Already-transmitted requests cannot '
        'be recalled. Withdrawal does not delete your Coach history or records you confirmed; '
        'account deletion is separate in Settings, and withdrawing the separate health data '
        'permission deletes health records, including Coach history, as described in section 4 '
        'of the Privacy Notice. Coach replies are general fitness and nutrition information, '
        'not medical advice, diagnosis or treatment, or a guarantee of safety or results. Stop '
        'if you feel unwell and seek appropriate professional advice. AI-generated content may '
        'be inaccurate, incomplete, misleading or out of date. Check important information '
        'independently before relying on it.\n\nFor this operation, information is received by '
        'AWS’s Amazon Bedrock service; content is not sent directly to Anthropic. Processing '
        'may take place outside Türkiye in one of the AWS EU Regions listed in section 5 of the '
        'Privacy Notice. See section 5 for recipients and processing locations, section 9 for '
        'the international-transfer arrangement, section 10 for retention and deletion of '
        'records and provider copies, and section 11 for your rights. You can read this '
        'information before deciding: https://www.axisaiapp.com/privacy. This permission covers '
        'only the operation described above; it does not authorize other AI features or the use '
        'of data outside their permitted scope.\n'
    ),
    ('d1-closure02-coach-candidate-r2', 'tr'): (
        "AxisAI'ın Koç mesajlarınızı yanıtlamak için gereken bilgileri Amazon Web Services’in "
        '(AWS) Amazon Bedrock hizmetine, Anthropic tarafından geliştirilen Claude modelleriyle '
        'işlenmek üzere göndermesine izin veriyor musunuz? Mesajlarınız, son konuşma geçmişiniz '
        've bunlarla ilgili hesap bilgileriniz bu kapsamdadır: tercihleriniz ve hedefleriniz, '
        'antrenman geçmişiniz ve devam eden antrenmanınız, beslenme kayıtlarınız ve '
        'hedefleriniz, vücut ölçüleriniz, toparlanma değerlendirmeleriniz, sakatlık veya sağlık '
        "kısıtlarınız, Koç'un sizin için yaptığı işlemlerin sonuçları ve yalnızca yayımlanan "
        "uygulama Koç'la paylaşmanıza izin veriyorsa bir görsel. Bunlar sağlıkla ilgili "
        'bilgiler içerebilir. İstediğinizde Koç kayıtlarınızı okuyabilir, tarif ettiğiniz bir '
        'yiyeceği tahmin edebilir, bu özellik varsa paylaştığınız bir görseli inceleyebilir ve '
        'yalnızca siz onayladıktan sonra kaydedilen bir öğün veya antrenman kaydı '
        'hazırlayabilir. Geçerli bir yanıt üretmek için gereken yeniden denemelerde bu bilgiler '
        "yetkili bir modele tekrar gönderilebilir.\n\nBu izin yalnızca Koç konuşmasını ve Koç'un "
        'bir konuşma içinde yaptığı yiyecek tahminlerini ve görsel incelemesini kapsar. '
        "Antrenman veya beslenme planı oluşturmayı, Pump Check'i, QR Menü analizini veya isteğe "
        "bağlı AI Hafıza'yı kapsamaz. Koç'u açmak veya önceki mesajları görüntülemek AI izni "
        'vermez. İzin vermeden antrenman ve yemek kaydı, olağan ilerleme takibi ve Koç '
        'gerektirmeyen diğer özellikleri kullanabilirsiniz.\n\nKoç iznini Ayarlar → Yapay zekâ '
        'paylaşım izinleri → Koç yolundan geri çekebilirsiniz. Onaylanan geri çekme, eski izne '
        'dayalı yeni yetkili Koç işlemlerini ve bekleyen Koç eylemlerini engeller. Önceden '
        'gönderilen istekler geri çağrılamaz. İzni geri çekmek Koç geçmişinizi veya '
        "onayladığınız kayıtları silmez; hesap silme Ayarlar'da ayrı bir işlemdir; ayrı sağlık "
        'verisi iznini geri çekmek ise Koç geçmişi dahil sağlık kayıtlarınızı Gizlilik ve '
        'Aydınlatma Metni’nin 4. bölümünde açıklandığı şekilde siler. Koç yanıtları genel '
        'fitness ve beslenme bilgisidir; tıbbi tavsiye, teşhis veya tedavi, güvenlik veya sonuç '
        'garantisi değildir. Kendinizi kötü hissederseniz durun ve uygun bir uzmana danışın. '
        'Yapay zekâ tarafından üretilen içerik hatalı, eksik, yanıltıcı veya güncel '
        'olmayabilir. Önemli bilgilere güvenmeden önce bağımsız olarak doğrulayın.\n\nBu işlemde '
        'bilgilerin alıcısı AWS’nin Amazon Bedrock hizmetidir; içerik doğrudan Anthropic’e '
        'gönderilmez. İşleme, Türkiye dışında, Gizlilik ve Aydınlatma Metni’nin 5. bölümünde '
        'listelenen AWS AB bölgelerinden birinde gerçekleşebilir. Alıcılar ve işleme yerleri '
        'için 5. bölüme, yurt dışı aktarım düzenlemesi için 9. bölüme, kayıtların ve sağlayıcı '
        'kopyalarının saklanması ve silinmesi için 10. bölüme, haklarınız için 11. bölüme '
        'bakın. Bu bilgileri karar vermeden önce okuyabilirsiniz: '
        'https://www.axisaiapp.com/privacy. Bu izin yalnızca yukarıda açıklanan işlem içindir; '
        'diğer yapay zekâ özelliklerini veya onların kullanamadığı verileri kullanma izni '
        'vermez.\n'
    ),
    ('d1-closure02-nutrition-plan-candidate', 'en'): (
        'Allow AxisAI to send the information needed to create your AI nutrition plan to Amazon '
        'Web Services’ (AWS) Amazon Bedrock service for processing using Claude models '
        'developed by Anthropic? This includes your nutrition targets, such as calories and '
        'macronutrients, your food preferences and the notes you give. Your raw age, gender, '
        'height and weight are not automatically included, but your targets are calculated from '
        'your body information, and your preferences and notes can mention diets, allergies or '
        'conditions. These facts can include health-related information. Repairs or retries '
        'needed to produce a valid plan may send this information again to an authorized model.\n'
        '\nThis permission covers nutrition-plan generation only. It does not permit Coach '
        'conversation, training-plan generation, photo analysis, QR Menu analysis or optional '
        'AI Memory. Reading your existing plan or logging food does not itself grant AI '
        'permission. You can decline and continue food logging, your nutrition targets and '
        'other non-AI features.\n\nWithdraw nutrition-plan permission in Settings → AI sharing '
        'permissions → Nutrition plan. Confirmed withdrawal blocks new authorized processing '
        'under the old permission. Already-transmitted requests cannot be recalled. Existing '
        'saved plans and food records are not deleted by withdrawal; account deletion is '
        'separate in Settings. AI nutrition plans may be unsuitable or wrong for you, including '
        'for allergies, intolerances or medical conditions. This is general nutrition guidance, '
        'not medical or dietetic advice or a guarantee of safety or results. Check ingredients '
        'yourself and seek appropriate professional advice if you have a health condition. '
        'AI-generated content may be inaccurate, incomplete, misleading or out of date. Check '
        'important information independently before relying on it.\n\nFor this operation, '
        'information is received by AWS’s Amazon Bedrock service; content is not sent directly '
        'to Anthropic. Processing may take place outside Türkiye in one of the AWS EU Regions '
        'listed in section 5 of the Privacy Notice. See section 5 for recipients and processing '
        'locations, section 9 for the international-transfer arrangement, section 10 for '
        'retention and deletion of records and provider copies, and section 11 for your rights. '
        'You can read this information before deciding: https://www.axisaiapp.com/privacy. This '
        'permission covers only the operation described above; it does not authorize other AI '
        'features or the use of data outside their permitted scope.\n'
    ),
    ('d1-closure02-nutrition-plan-candidate', 'tr'): (
        "AxisAI'ın AI beslenme planınızı oluşturmak için gereken bilgileri Amazon Web "
        'Services’in (AWS) Amazon Bedrock hizmetine, Anthropic tarafından geliştirilen Claude '
        'modelleriyle işlenmek üzere göndermesine izin veriyor musunuz? Kalori ve makro besin '
        'değerleri gibi beslenme hedefleriniz, yiyecek tercihleriniz ve verdiğiniz notlar bu '
        'kapsamdadır. Ham yaşınız, cinsiyetiniz, boyunuz ve kilonuz otomatik olarak dahil '
        'edilmez; ancak hedefleriniz vücut bilgilerinizden hesaplanır, tercihleriniz ve '
        'notlarınız da diyet, alerji veya rahatsızlıklardan söz edebilir. Bunlar sağlıkla '
        'ilgili bilgiler içerebilir. Geçerli bir plan üretmek için gereken düzeltme veya '
        'yeniden denemelerde bu bilgiler yetkili bir modele tekrar gönderilebilir.\n\nBu izin '
        'yalnızca beslenme planı oluşturmayı kapsar. Koç konuşmasını, antrenman planı '
        "oluşturmayı, fotoğraf analizini, QR Menü analizini veya isteğe bağlı AI Hafıza'yı "
        'kapsamaz. Mevcut planı görüntülemek veya yemek kaydetmek AI izni vermez. İzin vermeden '
        'yemek kaydı, beslenme hedefleriniz ve diğer AI dışı özellikleri kullanabilirsiniz.\n\n'
        'Beslenme planı iznini Ayarlar → Yapay zekâ paylaşım izinleri → Beslenme planı yolundan '
        'geri çekebilirsiniz. Onaylanan geri çekme, eski izne dayalı yeni yetkili işlemeyi '
        'engeller. Önceden gönderilen istekler geri çağrılamaz. İzni geri çekmek kayıtlı '
        "planları ve yemek kayıtlarını silmez; hesap silme Ayarlar'da ayrı bir işlemdir. AI "
        'beslenme planları alerjiler, intoleranslar veya rahatsızlıklar dahil size uygun '
        'olmayabilir veya hatalı olabilir. Genel beslenme rehberliği sunar; tıbbi veya '
        'diyetisyen tavsiyesi, güvenlik veya sonuç garantisi değildir. İçerikleri kendiniz '
        'kontrol edin ve bir sağlık sorununuz varsa uygun bir uzmana danışın. Yapay zekâ '
        'tarafından üretilen içerik hatalı, eksik, yanıltıcı veya güncel olmayabilir. Önemli '
        'bilgilere güvenmeden önce bağımsız olarak doğrulayın.\n\nBu işlemde bilgilerin alıcısı '
        'AWS’nin Amazon Bedrock hizmetidir; içerik doğrudan Anthropic’e gönderilmez. İşleme, '
        'Türkiye dışında, Gizlilik ve Aydınlatma Metni’nin 5. bölümünde listelenen AWS AB '
        'bölgelerinden birinde gerçekleşebilir. Alıcılar ve işleme yerleri için 5. bölüme, yurt '
        'dışı aktarım düzenlemesi için 9. bölüme, kayıtların ve sağlayıcı kopyalarının '
        'saklanması ve silinmesi için 10. bölüme, haklarınız için 11. bölüme bakın. Bu '
        'bilgileri karar vermeden önce okuyabilirsiniz: https://www.axisaiapp.com/privacy. Bu '
        'izin yalnızca yukarıda açıklanan işlem içindir; diğer yapay zekâ özelliklerini veya '
        'onların kullanamadığı verileri kullanma izni vermez.\n'
    ),
    ('d1-closure02-pump-check-candidate', 'en'): (
        'Allow AxisAI to send one photo you choose for Pump Check, together with the body '
        'region and setting you select and the description you write, to Amazon Web Services’ '
        '(AWS) Amazon Bedrock service for processing using Claude models developed by '
        'Anthropic? A body photo shows your physique and can indirectly reveal health-related '
        'or other sensitive information. Before sending, our server re-encodes the photo '
        'without embedded details such as location metadata; this does not hide what is visible '
        'in the picture. Retries needed to produce a valid result may send this information '
        'again to an authorized model.\n\nThis permission covers analysis of the single photo you '
        'submit only. It does not compare photos or measure change over time, and it does not '
        'permit Coach conversation, plan generation, QR Menu analysis or optional AI Memory. '
        'Choosing a photo or viewing your Pump Check history does not itself grant AI '
        'permission. Submit only photos of yourself that you want analysed. You can decline and '
        'continue all features that do not need Pump Check.\n\nWithdraw Pump Check permission in '
        'Settings → AI sharing permissions → Pump Check. Confirmed withdrawal blocks new '
        'authorized processing under the old permission. Already-transmitted requests cannot be '
        'recalled. Withdrawal does not delete saved Pump Check photos and results; account '
        'deletion is separate in Settings, and withdrawing the separate health data permission '
        'deletes Pump Check photos and results as described in section 4 of the Privacy Notice. '
        'AWS can keep records to operate its service and detect abuse, which can include '
        'reviewing images that appear to show illegal content. Pump Check gives general fitness '
        'feedback only; it does not identify you and is not medical advice, diagnosis or a '
        'body-composition measurement. AI-generated content may be inaccurate, incomplete, '
        'misleading or out of date. Check important information independently before relying on '
        'it.\n\nFor this operation, information is received by AWS’s Amazon Bedrock service; '
        'content is not sent directly to Anthropic. Processing may take place outside Türkiye '
        'in one of the AWS EU Regions listed in section 5 of the Privacy Notice. See section 5 '
        'for recipients and processing locations, section 9 for the international-transfer '
        'arrangement, section 10 for retention and deletion of records and provider copies, and '
        'section 11 for your rights. You can read this information before deciding: '
        'https://www.axisaiapp.com/privacy. This permission covers only the operation described '
        'above; it does not authorize other AI features or the use of data outside their '
        'permitted scope.\n'
    ),
    ('d1-closure02-pump-check-candidate', 'tr'): (
        "AxisAI'ın Pump Check için seçtiğiniz bir fotoğrafı, seçtiğiniz vücut bölgesi ve "
        'ortamla ve yazdığınız açıklamayla birlikte Amazon Web Services’in (AWS) Amazon Bedrock '
        'hizmetine, Anthropic tarafından geliştirilen Claude modelleriyle işlenmek üzere '
        'göndermesine izin veriyor musunuz? Bir vücut fotoğrafı fiziğinizi gösterir ve dolaylı '
        'olarak sağlıkla ilgili veya diğer hassas bilgileri ortaya koyabilir. Göndermeden önce '
        'sunucumuz fotoğrafı konum meta verisi gibi gömülü ayrıntılar olmadan yeniden kodlar; '
        'bu, fotoğrafta görüneni gizlemez. Geçerli bir sonuç üretmek için gereken yeniden '
        'denemelerde bu bilgiler yetkili bir modele tekrar gönderilebilir.\n\nBu izin yalnızca '
        'gönderdiğiniz tek fotoğrafın analizini kapsar. Fotoğrafları karşılaştırmaz veya zaman '
        'içindeki değişimi ölçmez; Koç konuşmasını, plan oluşturmayı, QR Menü analizini veya '
        "isteğe bağlı AI Hafıza'yı kapsamaz. Fotoğraf seçmek veya Pump Check geçmişinizi "
        'görüntülemek AI izni vermez. Yalnızca kendinize ait ve analiz edilmesini istediğiniz '
        'fotoğrafları gönderin. İzin vermeden Pump Check gerektirmeyen tüm özellikleri '
        'kullanabilirsiniz.\n\nPump Check iznini Ayarlar → Yapay zekâ paylaşım izinleri → Pump '
        'Check yolundan geri çekebilirsiniz. Onaylanan geri çekme, eski izne dayalı yeni '
        'yetkili işlemeyi engeller. Önceden gönderilen istekler geri çağrılamaz. İzni geri '
        "çekmek kayıtlı Pump Check fotoğraflarını ve sonuçlarını silmez; hesap silme Ayarlar'da "
        'ayrı bir işlemdir; ayrı sağlık verisi iznini geri çekmek ise Pump Check fotoğraflarını '
        've sonuçlarını Gizlilik ve Aydınlatma Metni’nin 4. bölümünde açıklandığı şekilde '
        'siler. AWS, hizmetini işletmek ve kötüye kullanımı tespit etmek için kayıt tutabilir; '
        'bu, yasa dışı içerik gösteriyor gibi görünen görsellerin incelenmesini içerebilir. '
        'Pump Check yalnızca genel fitness geri bildirimi verir; sizi tanımlamaz, tıbbi '
        'tavsiye, teşhis veya vücut kompozisyonu ölçümü değildir. Yapay zekâ tarafından '
        'üretilen içerik hatalı, eksik, yanıltıcı veya güncel olmayabilir. Önemli bilgilere '
        'güvenmeden önce bağımsız olarak doğrulayın.\n\nBu işlemde bilgilerin alıcısı AWS’nin '
        'Amazon Bedrock hizmetidir; içerik doğrudan Anthropic’e gönderilmez. İşleme, Türkiye '
        'dışında, Gizlilik ve Aydınlatma Metni’nin 5. bölümünde listelenen AWS AB bölgelerinden '
        'birinde gerçekleşebilir. Alıcılar ve işleme yerleri için 5. bölüme, yurt dışı aktarım '
        'düzenlemesi için 9. bölüme, kayıtların ve sağlayıcı kopyalarının saklanması ve '
        'silinmesi için 10. bölüme, haklarınız için 11. bölüme bakın. Bu bilgileri karar '
        'vermeden önce okuyabilirsiniz: https://www.axisaiapp.com/privacy. Bu izin yalnızca '
        'yukarıda açıklanan işlem içindir; diğer yapay zekâ özelliklerini veya onların '
        'kullanamadığı verileri kullanma izni vermez.\n'
    ),
    ('d1-closure02-qr-menu-candidate', 'en'): (
        'Allow AxisAI to send the content of a public menu web page you scan or enter, and the '
        'food descriptions in it, to Amazon Web Services’ (AWS) Amazon Bedrock service for '
        'processing using Claude models developed by Anthropic, to identify the dishes and '
        'estimate their nutrition values? To read the page, our server first sends a request to '
        'that public https:// website. Your personal targets, totals, body information and '
        'account details are not sent to the AI service; AxisAI uses your targets inside the '
        'app to score the results. Retries needed to produce a valid result may send this '
        'information again to an authorized model.\n\nThis permission covers QR Menu analysis '
        'only, including the nutrition estimates it produces for menu items. It works with '
        'public web and text menu pages; it does not read menu photos or PDF files. It does not '
        'permit Coach conversation, plan generation, Pump Check or optional AI Memory. Scanning '
        'a QR code or viewing earlier menu results does not itself grant AI permission. Items '
        'are added to your food log only if you choose them. You can decline and continue food '
        'search, manual food logging and other non-AI features.\n\nWithdraw QR Menu permission in '
        'Settings → AI sharing permissions → QR Menu. Confirmed withdrawal blocks new '
        'authorized processing under the old permission. Already-transmitted requests cannot be '
        'recalled. Saved menu results, cached menu results and food records you added are not '
        'deleted by withdrawal; account deletion is separate in Settings. Menu estimates are '
        'approximate and can be wrong, including about ingredients and allergens; check with '
        'the restaurant, especially if you have an allergy or a health condition. This is '
        'general nutrition information, not medical or dietetic advice. AI-generated content '
        'may be inaccurate, incomplete, misleading or out of date. Check important information '
        'independently before relying on it.\n\nFor this operation, information is received by '
        'AWS’s Amazon Bedrock service; content is not sent directly to Anthropic. Processing '
        'may take place outside Türkiye in one of the AWS EU Regions listed in section 5 of the '
        'Privacy Notice. See section 5 for recipients and processing locations, section 9 for '
        'the international-transfer arrangement, section 10 for retention and deletion of '
        'records and provider copies, and section 11 for your rights. You can read this '
        'information before deciding: https://www.axisaiapp.com/privacy. This permission covers '
        'only the operation described above; it does not authorize other AI features or the use '
        'of data outside their permitted scope.\n'
    ),
    ('d1-closure02-qr-menu-candidate', 'tr'): (
        "AxisAI'ın taradığınız veya girdiğiniz herkese açık bir menü web sayfasının içeriğini "
        've içindeki yiyecek açıklamalarını, yemekleri tanımak ve besin değerlerini tahmin '
        'etmek için Amazon Web Services’in (AWS) Amazon Bedrock hizmetine, Anthropic tarafından '
        'geliştirilen Claude modelleriyle işlenmek üzere göndermesine izin veriyor musunuz? '
        'Sayfayı okumak için sunucumuz önce o herkese açık https:// web sitesine bir istek '
        'gönderir. Kişisel hedefleriniz, toplamlarınız, vücut bilgileriniz ve hesap '
        'ayrıntılarınız yapay zekâ hizmetine gönderilmez; AxisAI sonuçları puanlamak için '
        'hedeflerinizi uygulama içinde kullanır. Geçerli bir sonuç üretmek için gereken yeniden '
        'denemelerde bu bilgiler yetkili bir modele tekrar gönderilebilir.\n\nBu izin yalnızca QR '
        'Menü analizini ve menü öğeleri için ürettiği besin değeri tahminlerini kapsar. Herkese '
        'açık web ve metin menü sayfalarıyla çalışır; menü fotoğraflarını veya PDF dosyalarını '
        "okumaz. Koç konuşmasını, plan oluşturmayı, Pump Check'i veya isteğe bağlı AI Hafıza'yı "
        'kapsamaz. QR kod taramak veya önceki menü sonuçlarını görüntülemek AI izni vermez. '
        'Öğeler yalnızca siz seçerseniz yemek kaydınıza eklenir. İzin vermeden besin arama, '
        'elle yemek kaydı ve diğer AI dışı özellikleri kullanabilirsiniz.\n\nQR Menü iznini '
        'Ayarlar → Yapay zekâ paylaşım izinleri → QR Menü yolundan geri çekebilirsiniz. '
        'Onaylanan geri çekme, eski izne dayalı yeni yetkili işlemeyi engeller. Önceden '
        'gönderilen istekler geri çağrılamaz. İzni geri çekmek kayıtlı menü sonuçlarını, '
        'önbellekteki menü sonuçlarını ve eklediğiniz yemek kayıtlarını silmez; hesap silme '
        "Ayarlar'da ayrı bir işlemdir. Menü tahminleri yaklaşıktır ve özellikle içerikler ve "
        'alerjenler konusunda hatalı olabilir; özellikle bir alerjiniz veya sağlık sorununuz '
        'varsa restorana danışın. Genel beslenme bilgisidir; tıbbi veya diyetisyen tavsiyesi '
        'değildir. Yapay zekâ tarafından üretilen içerik hatalı, eksik, yanıltıcı veya güncel '
        'olmayabilir. Önemli bilgilere güvenmeden önce bağımsız olarak doğrulayın.\n\nBu işlemde '
        'bilgilerin alıcısı AWS’nin Amazon Bedrock hizmetidir; içerik doğrudan Anthropic’e '
        'gönderilmez. İşleme, Türkiye dışında, Gizlilik ve Aydınlatma Metni’nin 5. bölümünde '
        'listelenen AWS AB bölgelerinden birinde gerçekleşebilir. Alıcılar ve işleme yerleri '
        'için 5. bölüme, yurt dışı aktarım düzenlemesi için 9. bölüme, kayıtların ve sağlayıcı '
        'kopyalarının saklanması ve silinmesi için 10. bölüme, haklarınız için 11. bölüme '
        'bakın. Bu bilgileri karar vermeden önce okuyabilirsiniz: '
        'https://www.axisaiapp.com/privacy. Bu izin yalnızca yukarıda açıklanan işlem içindir; '
        'diğer yapay zekâ özelliklerini veya onların kullanamadığı verileri kullanma izni '
        'vermez.\n'
    ),
    # Coach capability texts (B-1 r3, B-2 r2; year-end activation A).
    ('d1-closure03-coach-training-plan-candidate-r3', 'en'): (
        'Allow Coach to read and change your saved Training Plan when you ask? Coach already '
        'answers your messages under your Coach permission. With this additional permission, '
        'when you ask Coach about your saved Training Plan or ask for a change, AxisAI sends '
        'the information needed to answer or make that change to Amazon Web Services’ (AWS) '
        'Amazon Bedrock service for processing using Claude models developed by Anthropic. '
        'This includes your request and recent conversation, the content of your saved '
        'Training Plan (days, exercises including custom exercise names, exercise details '
        'such as equipment and target regions where available, sets and repetitions) and the '
        'results of the changes Coach prepares or makes. These facts can include '
        'health-related information. Retries needed to produce a valid answer may send this '
        'information again to an authorized model.\n'
        '\n'
        'Coach can prepare the specific change you ask for through AxisAI’s plan services. '
        'AxisAI shows you every proposed change, including a change of a single set, and '
        'saves it only after you confirm; if your request is unclear, Coach asks you to '
        'clarify. You can undo supported plan changes. This permission does not let Coach '
        'generate an entire new plan, and it does not cover your Nutrition Plan, Pump Check, '
        'QR Menu or optional AI Memory. You can decline and keep using ordinary Coach chat '
        'and all features that do not need this permission.\n'
        '\n'
        'Withdraw this permission in Settings → AI sharing permissions → Coach training '
        'plan. Withdrawing this permission or your Coach permission blocks new Coach access '
        'to your saved Training Plan and any pending change that relied on it. '
        'Already-transmitted requests cannot be recalled. Withdrawal does not undo changes '
        'already saved, and it does not delete your plan, your change history or your Coach '
        'history; account deletion is separate in Settings. Separate withdrawal of your '
        'health data permission triggers deletion of health records, including related '
        'health information in plan change history, as described in sections 4 and 10 of the '
        'Privacy Notice. Plan changes suggested by AI may be unsuitable or wrong. This is '
        'general fitness guidance, not medical advice or a guarantee of safety or results. '
        'Stop if you feel unwell and seek appropriate professional advice. AI-generated '
        'content may be inaccurate, incomplete, misleading or out of date. Check important '
        'information independently before relying on it.\n'
        '\n'
        'For this operation, information is received by AWS’s Amazon Bedrock service; '
        'content is not sent directly to Anthropic. Processing may take place outside '
        'Türkiye in one of the AWS EU Regions listed in section 5 of the Privacy Notice. See '
        'section 5 for recipients and processing locations, section 9 for the '
        'international-transfer arrangement, section 10 for retention and deletion of '
        'records and provider copies, and section 11 for your rights. You can read this '
        'information before deciding: https://www.axisaiapp.com/privacy. This permission '
        'covers only the operation described above; it does not authorize other AI features '
        'or the use of data outside their permitted scope.\n'
    ),
    ('d1-closure03-coach-training-plan-candidate-r3', 'tr'): (
        "Koç'un istediğinizde kayıtlı Antrenman Planınızı okumasına ve değiştirmesine izin "
        'veriyor musunuz? Koç mesajlarınızı zaten Koç izniniz kapsamında yanıtlar. Bu ek '
        "izinle Koç'a kayıtlı Antrenman Planınız hakkında soru sorduğunuzda veya planı "
        'değiştirmesini istediğinizde AxisAI, yanıt vermek veya değişikliği yapmak için '
        'gereken bilgileri Amazon Web Services’in (AWS) Amazon Bedrock hizmetine, Anthropic '
        'tarafından geliştirilen Claude modelleriyle işlenmek üzere gönderir. İsteğiniz ve '
        'son konuşma geçmişiniz, kayıtlı Antrenman Planınızın içeriği (günler, özel egzersiz '
        'adları dahil egzersizler, varsa ekipman ve hedef bölge gibi egzersiz ayrıntıları, '
        "set ve tekrar sayıları) ve Koç'un hazırladığı veya yaptığı değişikliklerin "
        'sonuçları bu kapsamdadır. Bunlar sağlıkla ilgili bilgiler içerebilir. Geçerli bir '
        'yanıt üretmek için gereken yeniden denemelerde bu bilgiler yetkili bir modele '
        'tekrar gönderilebilir.\n'
        '\n'
        "Koç, istediğiniz belirli değişikliği AxisAI'ın plan hizmetleri üzerinden "
        'hazırlayabilir. AxisAI, tek bir setlik değişiklik dahil önerilen her değişikliği '
        'size gösterir ve yalnızca siz onayladıktan sonra kaydeder; isteğiniz belirsizse Koç '
        'sizden açıklama ister. Desteklenen plan değişikliklerini geri alabilirsiniz. Bu '
        "izin Koç'un tamamen yeni bir plan oluşturmasına izin vermez; Beslenme Planınızı, "
        "Pump Check'i, QR Menü'yü veya isteğe bağlı AI Hafıza'yı kapsamaz. İzin vermeden "
        'olağan Koç sohbetini ve bu izni gerektirmeyen tüm özellikleri kullanmaya devam '
        'edebilirsiniz.\n'
        '\n'
        'Bu izni Ayarlar → Yapay zekâ paylaşım izinleri → Koç antrenman planı yolundan geri '
        "çekebilirsiniz. Bu izni veya Koç izninizi geri çekmeniz, Koç'un kayıtlı Antrenman "
        'Planınıza yeni erişimini ve bu izne dayanan bekleyen değişiklikleri engeller. '
        'Önceden gönderilen istekler geri çağrılamaz. Geri çekme, önceden kaydedilmiş '
        'değişiklikleri geri almaz; planınızı, değişiklik geçmişinizi veya Koç geçmişinizi '
        "silmez; hesap silme Ayarlar'da ayrı bir işlemdir. Ayrı sağlık verisi izninizi geri "
        'çekmeniz, Gizlilik ve Aydınlatma Metni’nin 4. ve 10. bölümlerinde açıklandığı '
        'şekilde, plan değişiklik geçmişindeki ilgili sağlık bilgileri dahil sağlık '
        'kayıtlarının silinmesi sürecini başlatır. AI tarafından önerilen plan '
        'değişiklikleri size uygun olmayabilir veya hatalı olabilir. Genel fitness '
        'rehberliği sunar; tıbbi tavsiye, güvenlik veya sonuç garantisi değildir. Kendinizi '
        'kötü hissederseniz durun ve uygun bir uzmana danışın. Yapay zekâ tarafından '
        'üretilen içerik hatalı, eksik, yanıltıcı veya güncel olmayabilir. Önemli bilgilere '
        'güvenmeden önce bağımsız olarak doğrulayın.\n'
        '\n'
        'Bu işlemde bilgilerin alıcısı AWS’nin Amazon Bedrock hizmetidir; içerik doğrudan '
        'Anthropic’e gönderilmez. İşleme, Türkiye dışında, Gizlilik ve Aydınlatma Metni’nin '
        '5. bölümünde listelenen AWS AB bölgelerinden birinde gerçekleşebilir. Alıcılar ve '
        'işleme yerleri için 5. bölüme, yurt dışı aktarım düzenlemesi için 9. bölüme, '
        'kayıtların ve sağlayıcı kopyalarının saklanması ve silinmesi için 10. bölüme, '
        'haklarınız için 11. bölüme bakın. Bu bilgileri karar vermeden önce okuyabilirsiniz: '
        'https://www.axisaiapp.com/tr/privacy. Bu izin yalnızca yukarıda açıklanan işlem '
        'içindir; diğer yapay zekâ özelliklerini veya onların kullanamadığı verileri '
        'kullanma izni vermez.\n'
    ),
    ('d1-closure03-coach-nutrition-plan-candidate-r2', 'en'): (
        'Allow Coach to use and change your saved Nutrition Plan when you ask? This '
        'additional permission works only together with your Coach permission and your '
        'separate Nutrition plan permission. When you ask, AxisAI sends the information '
        'needed to answer you or prepare the change to Amazon Web Services’ (AWS) Amazon '
        'Bedrock service for processing using Claude models developed by Anthropic. This '
        'includes your request and recent conversation, the meals in your saved Nutrition '
        'Plan with their food descriptions and amounts, your nutrition targets and food '
        'preferences, and the results of the changes Coach prepares or makes. These facts '
        'can include health-related information, such as diets, allergies or conditions you '
        'mention. Retries needed to produce a valid answer may send this information again '
        'to an authorized model.\n'
        '\n'
        'Coach can read your saved Nutrition Plan to answer you and can prepare a specific '
        'replacement, addition or removal of a food item. When reliable nutrient values for '
        'the item are unavailable, AxisAI estimates the entire affected meal and '
        'recalculates the day’s totals from its saved meals. These are estimates; values for '
        'other foods in the affected meal may change too. AxisAI shows you every proposed '
        'change and saves it only after you confirm. If a reliable recalculation cannot be '
        'completed, your plan is left unchanged. You can undo supported changes. This '
        'permission does not let Coach generate an entire new nutrition plan. It does not '
        'log food for you or change your food log, and it does not cover your Training Plan, '
        'Pump Check, QR Menu or optional AI Memory. You can decline and keep using ordinary '
        'Coach chat and all features that do not need this permission.\n'
        '\n'
        'Withdraw this permission in Settings → AI sharing permissions → Coach nutrition '
        'plan. Withdrawing this permission, your Coach permission or your Nutrition plan '
        'permission blocks new Coach access to your saved Nutrition Plan and any pending '
        'change that relied on it. Already-transmitted requests cannot be recalled. '
        'Withdrawal does not undo changes already saved, and it does not delete your plan, '
        'your change history or your Coach history; account deletion is separate in '
        'Settings. Separate withdrawal of your health data permission triggers deletion of '
        'health records, including related health information in plan change history, as '
        'described in sections 4 and 10 of the Privacy Notice. AI nutrition suggestions and '
        'estimates may be unsuitable or wrong for you, including for allergies, intolerances '
        'or medical conditions. This is general nutrition guidance, not medical or dietetic '
        'advice or a guarantee of safety or results. Check ingredients yourself and seek '
        'appropriate professional advice if you have a health condition. AI-generated '
        'content may be inaccurate, incomplete, misleading or out of date. Check important '
        'information independently before relying on it.\n'
        '\n'
        'For this operation, information is received by AWS’s Amazon Bedrock service; '
        'content is not sent directly to Anthropic. Processing may take place outside '
        'Türkiye in one of the AWS EU Regions listed in section 5 of the Privacy Notice. See '
        'section 5 for recipients and processing locations, section 9 for the '
        'international-transfer arrangement, section 10 for retention and deletion of '
        'records and provider copies, and section 11 for your rights. You can read this '
        'information before deciding: https://www.axisaiapp.com/privacy. This permission '
        'covers only the operation described above; it does not authorize other AI features '
        'or the use of data outside their permitted scope.\n'
    ),
    ('d1-closure03-coach-nutrition-plan-candidate-r2', 'tr'): (
        "Koç'un istediğinizde kayıtlı Beslenme Planınızı kullanmasına ve değiştirmesine izin "
        'veriyor musunuz? Bu ek izin yalnızca Koç izniniz ve ayrı Beslenme planı izninizle '
        'birlikte çalışır. İstediğinizde AxisAI, size yanıt vermek veya değişikliği '
        'hazırlamak için gereken bilgileri Amazon Web Services’in (AWS) Amazon Bedrock '
        'hizmetine, Anthropic tarafından geliştirilen Claude modelleriyle işlenmek üzere '
        'gönderir. İsteğiniz ve son konuşma geçmişiniz, kayıtlı Beslenme Planınızdaki '
        'öğünler ve bunlardaki besin açıklamaları ile miktarları, beslenme hedefleriniz ve '
        "yiyecek tercihleriniz ve Koç'un hazırladığı veya yaptığı değişikliklerin sonuçları "
        'bu kapsamdadır. Bunlar, belirttiğiniz diyetler, alerjiler veya rahatsızlıklar gibi '
        'sağlıkla ilgili bilgiler içerebilir. Geçerli bir yanıt üretmek için gereken yeniden '
        'denemelerde bu bilgiler yetkili bir modele tekrar gönderilebilir.\n'
        '\n'
        'Koç, size yanıt vermek için kayıtlı Beslenme Planınızı okuyabilir ve bir besinin '
        'belirli bir şekilde değiştirilmesini, eklenmesini veya kaldırılmasını '
        'hazırlayabilir. Besin için güvenilir besin değerleri yoksa AxisAI, etkilenen öğünün '
        'tamamını tahmin eder ve günün toplamlarını kayıtlı öğünlerden yeniden hesaplar. Bu '
        'değerler tahminidir; etkilenen öğündeki diğer besinlerin değerleri de değişebilir. '
        'AxisAI önerilen her değişikliği size gösterir ve yalnızca siz onayladıktan sonra '
        'kaydeder. Güvenilir bir yeniden hesaplama yapılamazsa planınız değiştirilmez. '
        "Desteklenen değişiklikleri geri alabilirsiniz. Bu izin Koç'un tamamen yeni bir "
        'beslenme planı oluşturmasına izin vermez. Sizin adınıza yemek kaydetmez veya yemek '
        "kaydınızı değiştirmez; Antrenman Planınızı, Pump Check'i, QR Menü'yü veya isteğe "
        "bağlı AI Hafıza'yı kapsamaz. İzin vermeden olağan Koç sohbetini ve bu izni "
        'gerektirmeyen tüm özellikleri kullanmaya devam edebilirsiniz.\n'
        '\n'
        'Bu izni Ayarlar → Yapay zekâ paylaşım izinleri → Koç beslenme planı yolundan geri '
        'çekebilirsiniz. Bu izni, Koç izninizi veya Beslenme planı izninizi geri çekmek, '
        "Koç'un kayıtlı Beslenme Planınıza yeni erişimini ve buna dayanan bekleyen "
        'değişiklikleri engeller. Önceden gönderilen istekler geri çağrılamaz. Geri çekme, '
        'önceden kaydedilmiş değişiklikleri geri almaz; planınızı, değişiklik geçmişinizi '
        "veya Koç geçmişinizi silmez; hesap silme Ayarlar'da ayrı bir işlemdir. Ayrı sağlık "
        'verisi izninizi geri çekmeniz, Gizlilik ve Aydınlatma Metni’nin 4. ve 10. '
        'bölümlerinde açıklandığı şekilde, plan değişiklik geçmişindeki ilgili sağlık '
        'bilgileri dahil sağlık kayıtlarının silinmesi sürecini başlatır. AI beslenme '
        'önerileri ve tahminleri alerjiler, intoleranslar veya rahatsızlıklar dahil size '
        'uygun olmayabilir veya hatalı olabilir. Genel beslenme rehberliği sunar; tıbbi veya '
        'diyetisyen tavsiyesi, güvenlik veya sonuç garantisi değildir. İçerikleri kendiniz '
        'kontrol edin ve bir sağlık sorununuz varsa uygun bir uzmana danışın. Yapay zekâ '
        'tarafından üretilen içerik hatalı, eksik, yanıltıcı veya güncel olmayabilir. Önemli '
        'bilgilere güvenmeden önce bağımsız olarak doğrulayın.\n'
        '\n'
        'Bu işlemde bilgilerin alıcısı AWS’nin Amazon Bedrock hizmetidir; içerik doğrudan '
        'Anthropic’e gönderilmez. İşleme, Türkiye dışında, Gizlilik ve Aydınlatma Metni’nin '
        '5. bölümünde listelenen AWS AB bölgelerinden birinde gerçekleşebilir. Alıcılar ve '
        'işleme yerleri için 5. bölüme, yurt dışı aktarım düzenlemesi için 9. bölüme, '
        'kayıtların ve sağlayıcı kopyalarının saklanması ve silinmesi için 10. bölüme, '
        'haklarınız için 11. bölüme bakın. Bu bilgileri karar vermeden önce okuyabilirsiniz: '
        'https://www.axisaiapp.com/tr/privacy. Bu izin yalnızca yukarıda açıklanan işlem '
        'içindir; diğer yapay zekâ özelliklerini veya onların kullanamadığı verileri '
        'kullanma izni vermez.\n'
    ),
    # PD6 Weekly AI evaluation (founder-approved text; year-end activation A).
    ('d1-pd6-weekly-checkin-review-v1', 'en'): (
        'If you allow Weekly AI evaluation and your Health information permission is active, '
        'AxisAI can automatically evaluate a new weekly check-in after you save it. To '
        'summarize what you recorded, show relevant changes and suggest actions for next '
        'week, AxisAI sends the check-in date, language, weight, training intensity, '
        'fatigue, sleep quality, nutrition adherence and progressive overload to Amazon Web '
        'Services (AWS) for processing by its Amazon Bedrock AI service. The request '
        'includes recorded comparisons where available, such as changes from your previous '
        'check-in and your weight change. These data can include health information.\n'
        '\n'
        'Amazon Bedrock uses Anthropic’s Claude Sonnet 5.5 model for this evaluation. '
        'Processing can take place in AWS Regions in Germany, Sweden, Italy, Spain, Ireland '
        'and France. AWS processes the request for AxisAI. AxisAI applies your separate '
        'explicit consent to this purpose under KVKK Article 5(1) and, for health data, '
        'Article 6(3)(a). The Privacy Policy explains the transfer safeguards and your '
        'rights at https://www.axisaiapp.com/privacy.\n'
        '\n'
        'You can decline and still save weekly check-ins. You can withdraw this permission '
        'at any time in Settings → AI sharing permissions → Weekly AI evaluation. Withdrawal '
        'stops new evaluations and prevents pending evaluations from being published. '
        'Requests already sent to AWS cannot be recalled. Completed evaluations stay visible '
        'in your check-in history while your Health information permission is active and the '
        'associated check-in is retained. If you withdraw your Health information permission '
        'or delete your account, completed evaluations are removed with the associated '
        'health records under the deletion rules in the Privacy Policy.\n'
    ),
    ('d1-pd6-weekly-checkin-review-v1', 'tr'): (
        'Haftalık yapay zekâ değerlendirmesine izin verirseniz ve Sağlık bilgisi izniniz '
        'geçerliyse AxisAI, yeni haftalık check-in’inizi kaydettiğinizde bu kaydı otomatik '
        'olarak değerlendirebilir. Kaydettiğiniz bilgileri özetlemek, ilgili değişiklikleri '
        'göstermek ve gelecek hafta için öneriler sunmak amacıyla AxisAI, kayıt tarihini, '
        'dil bilgisini, kilonuzu, antrenman yoğunluğunuzu, yorgunluk düzeyinizi, uyku '
        'kalitenizi, beslenme planınıza uyumunuzu ve kademeli yüklenme durumunuzu Amazon Web '
        'Services’e (AWS) gönderir. AWS bu verileri Amazon Bedrock yapay zekâ hizmetiyle '
        'işler. Varsa önceki kaydınıza göre değişiklikler ve kilo değişiminiz gibi kayıtlı '
        'karşılaştırmalar da isteğe eklenir. Bu veriler sağlık bilgisi içerebilir.\n'
        '\n'
        'Amazon Bedrock bu değerlendirme için Anthropic’in Claude Sonnet 5.5 modelini '
        'kullanır. İşleme Almanya, İsveç, İtalya, İspanya, İrlanda ve Fransa’daki AWS '
        'bölgelerinde gerçekleşebilir. AWS isteği AxisAI adına işler. AxisAI, bu amaçla '
        'verdiğiniz ayrı açık rızaya KVKK’nın 5. maddesinin birinci fıkrası ve sağlık '
        'verileri için 6. maddesinin üçüncü fıkrasının (a) bendi uyarınca dayanır. Yurt '
        'dışına aktarım güvenceleri ve haklarınız için https://www.axisaiapp.com/tr/privacy '
        'adresindeki Gizlilik Politikası’nı inceleyebilirsiniz.\n'
        '\n'
        'İzin vermeseniz de haftalık check-in’lerinizi kaydedebilirsiniz. Bu izni '
        'dilediğiniz zaman Ayarlar → Yapay zekâ paylaşım izinleri → Haftalık yapay zekâ '
        'değerlendirmesi bölümünden geri çekebilirsiniz. İzninizi geri çektiğinizde yeni '
        'değerlendirmeler durur ve bekleyen değerlendirmeler yayımlanmaz. AWS’ye daha önce '
        'gönderilmiş istekler geri alınamaz. Tamamlanmış değerlendirmeler, Sağlık bilgisi '
        'izniniz geçerli olduğu ve ilgili kayıt saklandığı sürece haftalık check-in '
        'geçmişinizde görünür. Sağlık bilgisi izninizi geri çekerseniz veya hesabınızı '
        'silerseniz tamamlanmış değerlendirmeler, Gizlilik Politikası’ndaki silme kuralları '
        'uyarınca ilgili sağlık kayıtlarıyla birlikte silinir.\n'
    ),
    # FD-4/FD-5 expanded versions (WS-C records 42/43/45). Registered, not launched:
    # LAUNCH_VERSIONS is unchanged; see ai_consent.EXPANSIONS and EXPANDED_OFFERS.
    ('v12-pump-check-analysis-v2', 'en'): (
        'Allow AxisAI to send one photo you choose for Pump Check, together with the body'
        ' region and setting you select, the description you write and the fitness goal '
        'saved in your profile, to Amazon Web Services’ (AWS) Amazon Bedrock service for '
        'processing using Claude models developed by Anthropic? The goal is used only to '
        'tailor the feedback to it. It is sent only if you have saved one, and only as '
        'the goal you chose, such as “build muscle” or “lose weight”; your target weight '
        'and other profile details are not sent. You can change your goal in your '
        'profile. A body photo shows your physique and can indirectly reveal '
        'health-related or other sensitive information. Before sending, our server '
        're-encodes the photo without embedded details such as location metadata; this '
        'does not hide what is visible in the picture. Retries needed to produce a valid '
        'result may send this information again to an authorized model.\n'
        '\n'
        'This permission covers analysis of the single photo you submit only. It does not'
        ' compare photos or measure change over time, and it does not permit Coach '
        'conversation, plan generation, QR Menu analysis or optional AI Memory. Choosing '
        'a photo or viewing your Pump Check history does not itself grant AI permission. '
        'Submit only photos of yourself that you want analysed. You can decline and '
        'continue all features that do not need Pump Check.\n'
        '\n'
        'Withdraw Pump Check permission in Settings → AI sharing permissions → Pump '
        'Check. Confirmed withdrawal blocks new authorized processing under the old '
        'permission. Already-transmitted requests cannot be recalled. Withdrawal does not'
        ' delete saved Pump Check photos and results; account deletion is separate in '
        'Settings, and withdrawing the separate health data permission deletes Pump Check'
        ' photos and results as described in section 4 of the Privacy Notice. AWS can '
        'keep records to operate its service and detect abuse, which can include '
        'reviewing images that appear to show illegal content. Pump Check gives general '
        'fitness feedback only; it does not identify you and is not medical advice, '
        'diagnosis or a body-composition measurement. AI-generated content may be '
        'inaccurate, incomplete, misleading or out of date. Check important information '
        'independently before relying on it.\n'
        '\n'
        'For this operation, information is received by AWS’s Amazon Bedrock service; '
        'content is not sent directly to Anthropic. Processing may take place outside '
        'Türkiye in one of the AWS EU Regions listed in section 5 of the Privacy Notice. '
        'See section 5 for recipients and processing locations, section 9 for the '
        'international-transfer arrangement, section 10 for retention and deletion of '
        'records and provider copies, and section 11 for your rights. You can read this '
        'information before deciding: https://www.axisaiapp.com/privacy. This permission '
        'covers only the operation described above; it does not authorize other AI '
        'features or the use of data outside their permitted scope.\n'
    ),
    ('v12-pump-check-analysis-v2', 'tr'): (
        "AxisAI'ın Pump Check için seçtiğiniz bir fotoğrafı, seçtiğiniz vücut bölgesi ve "
        'ortamla, yazdığınız açıklamayla ve profilinizde kayıtlı fitness hedefinizle '
        'birlikte Amazon Web Services’in (AWS) Amazon Bedrock hizmetine, Anthropic '
        'tarafından geliştirilen Claude modelleriyle işlenmek üzere göndermesine izin '
        'veriyor musunuz? Hedefiniz yalnızca geri bildirimi ona göre uyarlamak için '
        'kullanılır. Yalnızca kayıtlı bir hedefiniz varsa ve yalnızca seçtiğiniz hedef '
        'olarak, örneğin “kas kazanma” veya “kilo verme” şeklinde gönderilir; hedef '
        'kilonuz ve diğer profil bilgileriniz gönderilmez. Hedefinizi profilinizden '
        'değiştirebilirsiniz. Bir vücut fotoğrafı fiziğinizi gösterir ve dolaylı olarak '
        'sağlıkla ilgili veya diğer hassas bilgileri ortaya koyabilir. Göndermeden önce '
        'sunucumuz fotoğrafı konum meta verisi gibi gömülü ayrıntılar olmadan yeniden '
        'kodlar; bu, fotoğrafta görüneni gizlemez. Geçerli bir sonuç üretmek için gereken'
        ' yeniden denemelerde bu bilgiler yetkili bir modele tekrar gönderilebilir.\n'
        '\n'
        'Bu izin yalnızca gönderdiğiniz tek fotoğrafın analizini kapsar. Fotoğrafları '
        'karşılaştırmaz veya zaman içindeki değişimi ölçmez; Koç konuşmasını, plan '
        "oluşturmayı, QR Menü analizini veya isteğe bağlı AI Hafıza'yı kapsamaz. Fotoğraf"
        ' seçmek veya Pump Check geçmişinizi görüntülemek AI izni vermez. Yalnızca '
        'kendinize ait ve analiz edilmesini istediğiniz fotoğrafları gönderin. İzin '
        'vermeden Pump Check gerektirmeyen tüm özellikleri kullanabilirsiniz.\n'
        '\n'
        'Pump Check iznini Ayarlar → Yapay zekâ paylaşım izinleri → Pump Check yolundan '
        'geri çekebilirsiniz. Onaylanan geri çekme, eski izne dayalı yeni yetkili '
        'işlemeyi engeller. Önceden gönderilen istekler geri çağrılamaz. İzni geri çekmek'
        " kayıtlı Pump Check fotoğraflarını ve sonuçlarını silmez; hesap silme Ayarlar'da"
        ' ayrı bir işlemdir; ayrı sağlık verisi iznini geri çekmek ise Pump Check '
        'fotoğraflarını ve sonuçlarını Gizlilik ve Aydınlatma Metni’nin 4. bölümünde '
        'açıklandığı şekilde siler. AWS, hizmetini işletmek ve kötüye kullanımı tespit '
        'etmek için kayıt tutabilir; bu, yasa dışı içerik gösteriyor gibi görünen '
        'görsellerin incelenmesini içerebilir. Pump Check yalnızca genel fitness geri '
        'bildirimi verir; sizi tanımlamaz, tıbbi tavsiye, teşhis veya vücut kompozisyonu '
        'ölçümü değildir. Yapay zekâ tarafından üretilen içerik hatalı, eksik, yanıltıcı '
        'veya güncel olmayabilir. Önemli bilgilere güvenmeden önce bağımsız olarak '
        'doğrulayın.\n'
        '\n'
        'Bu işlemde bilgilerin alıcısı AWS’nin Amazon Bedrock hizmetidir; içerik doğrudan'
        ' Anthropic’e gönderilmez. İşleme, Türkiye dışında, Gizlilik ve Aydınlatma '
        'Metni’nin 5. bölümünde listelenen AWS AB bölgelerinden birinde gerçekleşebilir. '
        'Alıcılar ve işleme yerleri için 5. bölüme, yurt dışı aktarım düzenlemesi için 9.'
        ' bölüme, kayıtların ve sağlayıcı kopyalarının saklanması ve silinmesi için 10. '
        'bölüme, haklarınız için 11. bölüme bakın. Bu bilgileri karar vermeden önce '
        'okuyabilirsiniz: https://www.axisaiapp.com/privacy. Bu izin yalnızca yukarıda '
        'açıklanan işlem içindir; diğer yapay zekâ özelliklerini veya onların '
        'kullanamadığı verileri kullanma izni vermez.\n'
    ),
    ('d1-pd6-weekly-checkin-review-v2', 'en'): (
        'If you allow Weekly AI evaluation and your Health information permission is '
        'active, AxisAI can automatically evaluate a new weekly check-in after you save '
        'it. To summarize what you recorded, show relevant changes and suggest actions '
        'for next week, AxisAI sends the check-in date, language, weight, training '
        'intensity, fatigue, sleep quality, nutrition adherence and progressive overload '
        'to Amazon Web Services (AWS) for processing by its Amazon Bedrock AI service. '
        'The request includes recorded comparisons where available, such as changes from '
        'your previous check-in and your weight change. The request also includes a '
        'summary of the workouts you completed in AxisAI over up to the last 12 weeks: '
        'the dates of completed workouts and, for each exercise you performed, its name '
        'and the weight and repetitions you logged for each set. AxisAI uses this to '
        'compare your logged training with your check-in answers, including progressive '
        'overload. Food you log is not included. These data can include health '
        'information.\n'
        '\n'
        'Amazon Bedrock uses Anthropic’s Claude Sonnet 5.5 model for this evaluation. '
        'Processing can take place in AWS Regions in Germany, Sweden, Italy, Spain, '
        'Ireland and France. AWS processes the request for AxisAI. AxisAI applies your '
        'separate explicit consent to this purpose under KVKK Article 5(1) and, for '
        'health data, Article 6(3)(a). The Privacy Policy explains the transfer '
        'safeguards and your rights at https://www.axisaiapp.com/privacy.\n'
        '\n'
        'You can decline and still save weekly check-ins. You can withdraw this '
        'permission at any time in Settings → AI sharing permissions → Weekly AI '
        'evaluation. Withdrawal stops new evaluations and prevents pending evaluations '
        'from being published. Requests already sent to AWS cannot be recalled. Completed'
        ' evaluations stay visible in your check-in history while your Health information'
        ' permission is active and the associated check-in is retained. If you withdraw '
        'your Health information permission or delete your account, completed evaluations'
        ' are removed with the associated health records under the deletion rules in the '
        'Privacy Policy.\n'
    ),
    ('d1-pd6-weekly-checkin-review-v2', 'tr'): (
        'Haftalık yapay zekâ değerlendirmesine izin verirseniz ve Sağlık bilgisi izniniz '
        'geçerliyse AxisAI, yeni haftalık check-in’inizi kaydettiğinizde bu kaydı '
        'otomatik olarak değerlendirebilir. Kaydettiğiniz bilgileri özetlemek, ilgili '
        'değişiklikleri göstermek ve gelecek hafta için öneriler sunmak amacıyla AxisAI, '
        'kayıt tarihini, dil bilgisini, kilonuzu, antrenman yoğunluğunuzu, yorgunluk '
        'düzeyinizi, uyku kalitenizi, beslenme planınıza uyumunuzu ve kademeli yüklenme '
        'durumunuzu Amazon Web Services’e (AWS) gönderir. AWS bu verileri Amazon Bedrock '
        'yapay zekâ hizmetiyle işler. Varsa önceki kaydınıza göre değişiklikler ve kilo '
        'değişiminiz gibi kayıtlı karşılaştırmalar da isteğe eklenir. İstek ayrıca son 12'
        ' haftaya kadar AxisAI’da tamamladığınız antrenmanların bir özetini içerir: '
        'tamamlanan antrenmanların tarihleri ve yaptığınız her egzersizin adı ile her set'
        ' için kaydettiğiniz ağırlık ve tekrar sayısı. AxisAI bu bilgileri, kaydettiğiniz'
        ' antrenmanları kademeli yüklenme dahil check-in yanıtlarınızla karşılaştırmak '
        'için kullanır. Kaydettiğiniz yiyecekler dahil edilmez. Bu veriler sağlık bilgisi'
        ' içerebilir.\n'
        '\n'
        'Amazon Bedrock bu değerlendirme için Anthropic’in Claude Sonnet 5.5 modelini '
        'kullanır. İşleme Almanya, İsveç, İtalya, İspanya, İrlanda ve Fransa’daki AWS '
        'bölgelerinde gerçekleşebilir. AWS isteği AxisAI adına işler. AxisAI, bu amaçla '
        'verdiğiniz ayrı açık rızaya KVKK’nın 5. maddesinin birinci fıkrası ve sağlık '
        'verileri için 6. maddesinin üçüncü fıkrasının (a) bendi uyarınca dayanır. Yurt '
        'dışına aktarım güvenceleri ve haklarınız için '
        'https://www.axisaiapp.com/tr/privacy adresindeki Gizlilik Politikası’nı '
        'inceleyebilirsiniz.\n'
        '\n'
        'İzin vermeseniz de haftalık check-in’lerinizi kaydedebilirsiniz. Bu izni '
        'dilediğiniz zaman Ayarlar → Yapay zekâ paylaşım izinleri → Haftalık yapay zekâ '
        'değerlendirmesi bölümünden geri çekebilirsiniz. İzninizi geri çektiğinizde yeni '
        'değerlendirmeler durur ve bekleyen değerlendirmeler yayımlanmaz. AWS’ye daha '
        'önce gönderilmiş istekler geri alınamaz. Tamamlanmış değerlendirmeler, Sağlık '
        'bilgisi izniniz geçerli olduğu ve ilgili kayıt saklandığı sürece haftalık '
        'check-in geçmişinizde görünür. Sağlık bilgisi izninizi geri çekerseniz veya '
        'hesabınızı silerseniz tamamlanmış değerlendirmeler, Gizlilik Politikası’ndaki '
        'silme kuralları uyarınca ilgili sağlık kayıtlarıyla birlikte silinir.\n'
    ),
    # V12-08 Pump Check comparison (WS-C records 41/42/47, FD-4 goal amendment).
    # Registered, not launched: not in LAUNCH_VERSIONS; FD-1 gates activation.
    ('v12-pump-check-comparison-v1', 'en'): (
        'Allow AxisAI to send two of your saved Pump Check photos of the same body '
        'region that you select or confirm, an earlier one and a later one, together '
        'with the body region, the settings you chose, the descriptions you wrote, the '
        'dates the photos were taken and the fitness goal saved in your profile, to '
        'Amazon Web Services’ (AWS) Amazon Bedrock service for processing using Claude '
        'models developed by Anthropic, to describe visible differences between them? '
        'The goal is used only to tailor the feedback to it. It is sent only if you '
        'have saved one, and only as the goal you chose, such as “build muscle” or '
        '“lose weight”; your target weight and other profile details are not sent. You '
        'can change your goal in your profile. Body photos show your physique, and '
        'comparing them over time can indirectly reveal health-related or other '
        'sensitive information. Before sending, our server re-encodes each photo '
        'without embedded details such as location metadata; this does not hide what '
        'is visible in the pictures. Retries needed to produce a valid result may send '
        'this information again to an authorized model.\n\nThis permission covers Pump '
        'Check comparison only. The earlier photo can be any Pump Check photo of the '
        'same body region that is still saved in your account, including photos saved '
        'before you gave this permission. AxisAI sends only the two photos you select '
        'or confirm for each comparison and does not compare photos without your '
        'request. The result describes visible differences, for example in muscle '
        'fullness (pump), visible veins, definition and overall appearance, and says '
        'how comparable the photos are; lighting, pose, timing and a recent workout '
        'can affect it. It does not measure body fat, muscle growth or body '
        'composition. Analysing a single photo needs the separate Pump Check '
        'permission. This permission does not permit Coach conversation, plan '
        'generation, QR Menu analysis or optional AI Memory. Comparison is available '
        'only while your health data permission is active. You can decline and '
        'continue all features that do not need Pump Check comparison.\n\nWithdraw this '
        'permission in Settings → AI sharing permissions → Pump Check comparison. '
        'Confirmed withdrawal blocks new comparisons, and a comparison that has not '
        'finished is not saved. Already-transmitted requests cannot be recalled. '
        'Withdrawal does not delete saved comparison results. Deleting either photo '
        'deletes the comparisons that use it; withdrawing the separate health data '
        'permission deletes Pump Check photos, results and comparisons as described in '
        'section 4 of the Privacy Notice; account deletion is separate in Settings. '
        'AWS can keep records to operate its service and detect abuse, which can '
        'include reviewing images that appear to show illegal content. Pump Check '
        'comparison gives general fitness feedback only; it does not identify you and '
        'is not medical advice, diagnosis or a body-composition measurement. '
        'AI-generated content may be inaccurate, incomplete, misleading or out of '
        'date. Check important information independently before relying on it.\n\nFor '
        'this operation, information is received by AWS’s Amazon Bedrock service; '
        'content is not sent directly to Anthropic. Processing may take place outside '
        'Türkiye in one of the AWS EU Regions listed in section 5 of the Privacy '
        'Notice. See section 5 for recipients and processing locations, section 9 for '
        'the international-transfer arrangement, section 10 for retention and deletion '
        'of records and provider copies, and section 11 for your rights. You can read '
        'this information before deciding: https://www.axisaiapp.com/privacy. This '
        'permission covers only the operation described above; it does not authorize '
        'other AI features or the use of data outside their permitted scope.\n'
    ),
    ('v12-pump-check-comparison-v1', 'tr'): (
        "AxisAI'ın seçtiğiniz veya onayladığınız, aynı vücut bölgesine ait kayıtlı iki "
        'Pump Check fotoğrafınızı (daha eski bir fotoğraf ve daha yeni bir fotoğraf), '
        'vücut bölgesi, seçtiğiniz ortamlar, yazdığınız açıklamalar, fotoğrafların '
        'çekildiği tarihler ve profilinizde kayıtlı fitness hedefinizle birlikte, '
        'aralarındaki görünür farkları açıklamak için Amazon Web Services’in (AWS) '
        'Amazon Bedrock hizmetine, Anthropic tarafından geliştirilen Claude '
        'modelleriyle işlenmek üzere göndermesine izin veriyor musunuz? Hedefiniz '
        'yalnızca geri bildirimi ona göre uyarlamak için kullanılır. Yalnızca kayıtlı '
        'bir hedefiniz varsa ve yalnızca seçtiğiniz hedef olarak, örneğin “kas '
        'kazanma” veya “kilo verme” şeklinde gönderilir; hedef kilonuz ve diğer profil '
        'bilgileriniz gönderilmez. Hedefinizi profilinizden değiştirebilirsiniz. Vücut '
        'fotoğrafları fiziğinizi gösterir; bunların zaman içinde karşılaştırılması '
        'dolaylı olarak sağlıkla ilgili veya diğer hassas bilgileri ortaya koyabilir. '
        'Göndermeden önce sunucumuz her fotoğrafı konum meta verisi gibi gömülü '
        'ayrıntılar olmadan yeniden kodlar; bu, fotoğraflarda görüneni gizlemez. '
        'Geçerli bir sonuç üretmek için gereken yeniden denemelerde bu bilgiler '
        'yetkili bir modele tekrar gönderilebilir.\n\nBu izin yalnızca Pump Check '
        'karşılaştırmasını kapsar. Daha eski fotoğraf, bu izni vermeden önce '
        'kaydettikleriniz dahil, hesabınızda hâlâ kayıtlı olan aynı vücut bölgesine '
        'ait herhangi bir Pump Check fotoğrafı olabilir. AxisAI her karşılaştırma için '
        'yalnızca seçtiğiniz veya onayladığınız iki fotoğrafı gönderir ve isteğiniz '
        'olmadan fotoğrafları karşılaştırmaz. Sonuç; örneğin kas dolgunluğu (pump), '
        'görünür damarlar, belirginlik ve genel görünümdeki görünür farkları açıklar '
        've fotoğrafların ne kadar karşılaştırılabilir olduğunu belirtir; ışık, poz, '
        'zamanlama ve yakın zamanda yapılan bir antrenman sonucu etkileyebilir. Vücut '
        'yağını, kas gelişimini veya vücut kompozisyonunu ölçmez. Tek bir fotoğrafın '
        'analizi ayrı Pump Check iznini gerektirir. Bu izin Koç konuşmasını, plan '
        "oluşturmayı, QR Menü analizini veya isteğe bağlı AI Hafıza'yı kapsamaz. "
        'Karşılaştırma yalnızca sağlık verisi izniniz geçerliyken kullanılabilir. İzin '
        'vermeden Pump Check karşılaştırması gerektirmeyen tüm özellikleri '
        'kullanabilirsiniz.\n\nBu izni Ayarlar → Yapay zekâ paylaşım izinleri → Pump '
        'Check karşılaştırması yolundan geri çekebilirsiniz. Onaylanan geri çekme yeni '
        'karşılaştırmaları engeller; tamamlanmamış bir karşılaştırma kaydedilmez. '
        'Önceden gönderilen istekler geri çağrılamaz. İzni geri çekmek kayıtlı '
        'karşılaştırma sonuçlarını silmez. Fotoğraflardan birini silmek, o fotoğrafı '
        'kullanan karşılaştırmaları da siler; ayrı sağlık verisi iznini geri çekmek '
        'Pump Check fotoğraflarını, sonuçlarını ve karşılaştırmalarını Gizlilik ve '
        'Aydınlatma Metni’nin 4. bölümünde açıklandığı şekilde siler; hesap silme '
        "Ayarlar'da ayrı bir işlemdir. AWS, hizmetini işletmek ve kötüye kullanımı "
        'tespit etmek için kayıt tutabilir; bu, yasa dışı içerik gösteriyor gibi '
        'görünen görsellerin incelenmesini içerebilir. Pump Check karşılaştırması '
        'yalnızca genel fitness geri bildirimi verir; sizi tanımlamaz, tıbbi tavsiye, '
        'teşhis veya vücut kompozisyonu ölçümü değildir. Yapay zekâ tarafından '
        'üretilen içerik hatalı, eksik, yanıltıcı veya güncel olmayabilir. Önemli '
        'bilgilere güvenmeden önce bağımsız olarak doğrulayın.\n\nBu işlemde bilgilerin '
        'alıcısı AWS’nin Amazon Bedrock hizmetidir; içerik doğrudan Anthropic’e '
        'gönderilmez. İşleme, Türkiye dışında, Gizlilik ve Aydınlatma Metni’nin 5. '
        'bölümünde listelenen AWS AB bölgelerinden birinde gerçekleşebilir. Alıcılar '
        've işleme yerleri için 5. bölüme, yurt dışı aktarım düzenlemesi için 9. '
        'bölüme, kayıtların ve sağlayıcı kopyalarının saklanması ve silinmesi için 10. '
        'bölüme, haklarınız için 11. bölüme bakın. Bu bilgileri karar vermeden önce '
        'okuyabilirsiniz: https://www.axisaiapp.com/privacy. Bu izin yalnızca yukarıda '
        'açıklanan işlem içindir; diğer yapay zekâ özelliklerini veya onların '
        'kullanamadığı verileri kullanma izni vermez.\n'
    ),
})
# Exact active versions, selected only by reviewed source after approval.
# Historical contracts may remain in POLICIES but cannot open new launch work.
LAUNCH_VERSIONS = MappingProxyType({
    "training.plan": "d1-closure01-training-candidate",
    "coach.conversation": "d1-closure02-coach-candidate-r2",
    "nutrition.plan": "d1-closure02-nutrition-plan-candidate",
    "pump_check.analysis": "d1-closure02-pump-check-candidate",
    "qr_menu.analysis": "d1-closure02-qr-menu-candidate",
    "coach.weekly_checkin_review": "d1-pd6-weekly-checkin-review-v1",
    "coach.training_plan_edit": "d1-closure03-coach-training-plan-candidate-r3",
    "coach.nutrition_plan_access": "d1-closure03-coach-nutrition-plan-candidate-r2",
    # V12-08 FD-1: offered only after the founder approves the text and the
    # Privacy §5 comparison line is published (WS-C 41_/42_/47_).
    "pump_check.comparison": "v12-pump-check-comparison-v1",
})
LOCALES = frozenset({"en", "tr"})
#: Record 43 C-7, the per-purpose activation switch for FD-4/FD-5: the
#: expanded versions (``ai_consent.EXPANSIONS``) whose offer, grant and binding
#: are open. Reviewed source only, never an environment or request value, like
#: LAUNCH_VERSIONS. Founder FD-1 GO 12-22 approved the Privacy §5 / Terms
#: text that discloses FD-4, FD-5 and Pump Check comparison. PRECONDITION
#: (43 P-6, 42 V-5, FD-1): no production deploy of this source until the
#: notice and Terms are published and verified live (FD-1 package §4 step 5).
EXPANDED_OFFERS: frozenset = frozenset({
    "v12-pump-check-analysis-v2", "d1-pd6-weekly-checkin-review-v2"})


def localized_texts(policy):
    """Return an EN/TR pair only when both match the immutable D1 contract.

    No fallback to another language, draft version, remote page or runtime
    setting. A partial/misconfigured release offers no affirmative action.
    """
    if ai_consent.POLICIES.get(policy.version) != policy:
        return None
    expected = dict(policy.texts)
    if set(expected) != LOCALES or len(policy.texts) != len(LOCALES):
        return None
    texts = {}
    for locale in sorted(LOCALES):
        body = PUBLISHED_TEXTS.get((policy.version, locale))
        if (not isinstance(body, str) or not body.strip()
                or sha256(body.encode("utf-8")).hexdigest() != expected[locale]):
            return None
        texts[locale] = body
    return texts


def available_disclosures():
    """D1's public metadata plus the exact reviewed text a client must display.

    Used by ai_consent._public; grants independently verify this same pair.
    This helper cannot grant, authorize dispatch, or bypass the endpoint gate.
    """
    from app.services import coach_capabilities
    capabilities = {spec.purpose: name for name, spec in coach_capabilities.SPECS.items()}
    disclosures = []
    for policy in ai_consent.POLICIES.values():
        if LAUNCH_VERSIONS and LAUNCH_VERSIONS.get(policy.purpose) != policy.version:
            continue
        if policy.version in ai_consent.EXPANSIONS:
            # Record 43 C-1: the legacy listing never carries an expanded
            # version, whatever LAUNCH_VERSIONS or the switch say.
            continue
        texts = localized_texts(policy)
        if texts is None:
            continue
        capability = capabilities.get(policy.purpose)
        if capability is not None and not coach_capabilities.version_open(capability, policy):
            # #533 D-2: a Coach capability contract is published only while its
            # exact version is approved and launched (``version_open``), so a
            # registered but unapproved capability never shows an Allow.
            continue
        disclosures.append(_entry(policy, texts))
    return disclosures


def _entry(policy, texts):
    return {
        "version": policy.version,
        "purpose": policy.purpose,
        "categories": list(policy.categories),
        "recipients": [list(recipient) for recipient in policy.recipients],
        "external_scopes": list(policy.external_scopes),
        "contract_digest": ai_consent.contract_digest(policy),
        "texts": dict(policy.texts),
        "localized_texts": texts,
    }


def upgrade_disclosures():
    """Record 43 C-2: the expanded offers, in the ``available_disclosures`` shape.

    Account-independent and empty until a purpose's switch opens
    (``ai_consent.expansion_open``). Offering grants nothing: a V1.2 client
    shows the full text and the user grants it with its own digest (C-3/C-8).
    """
    offers = []
    for version in ai_consent.EXPANSIONS:
        if ai_consent.expansion_open(version):
            policy = ai_consent.POLICIES[version]
            offers.append(_entry(policy, localized_texts(policy)))
    return offers


#: V12-03 onboarding presentation: four feature groups, in display order.
#: Grouping is presentation only. Every purpose keeps its own disclosure, its
#: own affirmative grant (one ``ai_consent.mutate`` per purpose) and its own
#: withdrawal; selecting a group never grants, and no grant implies another.
DISCLOSURE_GROUPS = (
    ("training", ("training.plan",)),
    ("nutrition", ("nutrition.plan", "qr_menu.analysis")),
    ("coach_weekly_checkin", ("coach.conversation", "coach.weekly_checkin_review")),
    # V12-08 W8-9: comparison after analysis. Shown only once offered (FD-1).
    ("visual_progress", ("pump_check.analysis", "pump_check.comparison")),
)

#: WS-C record 45 §7.1 (R-1): the two Coach capabilities stay offered IN
#: CONTEXT only (#533 capability request card, Settings), never in a group, so
#: grouped onboarding does not present them. Explicit set, not mere absence
#: from the tuple: the ``other`` fallback would otherwise show them.
#: ``available_disclosures`` is unaffected (C-1).
CONTEXT_ONLY_PURPOSES = frozenset({"coach.training_plan_edit", "coach.nutrition_plan_access"})


def disclosure_groups(disclosures):
    """Groups over the purposes ``disclosures`` actually offers, in order.

    A purpose that is not offered right now (unpublished, unapproved
    capability) is left out; a group with nothing offered is omitted. A
    purpose missing from every group cannot be hidden by this projection:
    it is appended in an ``other`` group so a client still shows it.
    A context-only purpose (``CONTEXT_ONLY_PURPOSES``) is in no group at all.
    """
    offered = [entry["purpose"] for entry in disclosures
               if entry["purpose"] not in CONTEXT_ONLY_PURPOSES]
    grouped = []
    placed = set()
    for group_id, purposes in DISCLOSURE_GROUPS:
        present = [purpose for purpose in purposes if purpose in offered]
        placed.update(purposes)
        if present:
            grouped.append({"id": group_id, "purposes": present})
    rest = [purpose for purpose in offered if purpose not in placed]
    if rest:
        grouped.append({"id": "other", "purposes": rest})
    return grouped
