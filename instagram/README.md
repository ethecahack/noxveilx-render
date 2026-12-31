# نشر إنستغرام التلقائي لحساب @fariz.kanaan

- `posts/` نصوص المنشورات ومصادرها. أي تعديل فيها يصمّم الصور ويحفظها في فرع `instagram-media`.
- `queue.json` الطابور. ما ينزل إلا المنشور اللي عليه `approved: true`.
- `publish.py` ينشر واحدًا كل يوم الساعة 9 مساءً بتوقيت مكة. السجل في فرع `instagram-state`.
- السر المطلوب في GitHub: `IG_ACCESS_TOKEN`.

**التشغيل والإيقاف:** Actions ← FARIZ KANAAN - Instagram ← Run workflow، ثم `check` للفحص أو `on` للتشغيل أو `off` للإيقاف.

إذا فشل منشور يوقف النشر كله ويوصلك تنبيه من GitHub. ما يعيد المحاولة لحاله.
