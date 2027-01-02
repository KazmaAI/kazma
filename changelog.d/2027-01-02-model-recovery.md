## Chat detects stalled replies (2027-01-02)

**Chat** · Kazma treats a stream that sends only keepalives for the full read timeout as a cut reply.

Answer text, reasoning and tool calls keep the stream open. When a worker has an eligible backup, Kazma waits at most once for up to 10 seconds after a rate limit before switching models.

تتعامل كاظمه مع الرد على أنه انقطع إذا انقضت مهلة القراءة ولم تصل إلا إشارات اتصال. يتجدد الانتظار مع نص الإجابة أو التفكير أو أجزاء استدعاء أداة. وعند تقييد الطلبات، تنتظر كاظمه مرة واحدة على الأكثر لمدة لا تتجاوز عشر ثوانٍ قبل الانتقال إلى نموذج احتياطي يُسمح للعامل باستخدامه.
