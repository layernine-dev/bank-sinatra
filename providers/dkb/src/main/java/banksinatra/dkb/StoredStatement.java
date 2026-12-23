package banksinatra.dkb;

import java.nio.file.Path;

record StoredStatement(
    Path path,
    String sha256,
    boolean receiptConfirmed
) {}
