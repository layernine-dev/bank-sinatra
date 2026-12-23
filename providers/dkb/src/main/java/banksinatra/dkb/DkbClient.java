package banksinatra.dkb;

import java.nio.charset.Charset;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.Date;
import java.util.List;
import org.kapott.hbci.GV.HBCIJob;
import org.kapott.hbci.GV_Result.GVRKontoauszug;
import org.kapott.hbci.GV_Result.GVRKontoauszug.GVRKontoauszugEntry;
import org.kapott.hbci.comm.Comm;
import org.kapott.hbci.manager.HBCIHandler;
import org.kapott.hbci.manager.HBCIUtils;
import org.kapott.hbci.passport.AbstractHBCIPassport;
import org.kapott.hbci.passport.HBCIPassport;
import org.kapott.hbci.status.HBCIExecStatus;
import org.kapott.hbci.structures.Konto;

final class DkbClient implements AutoCloseable {
    private static final String STATEMENT_JOB = "KontoauszugPdf";
    private static final String RECEIPT_JOB = "Receipt";

    private final HBCIPassport passport;
    private final HBCIHandler handler;

    DkbClient(Config config, Path passportFile) {
        java.util.Properties properties = new java.util.Properties();
        properties.setProperty("log.loglevel.default", "0");
        properties.setProperty(
            "client.passport.PinTan.filename",
            passportFile.toAbsolutePath().normalize().toString()
        );
        properties.setProperty("client.passport.PinTan.init", "1");
        properties.setProperty("client.passport.PinTan.checkcert", "1");
        properties.setProperty("client.product.name", config.productId());
        properties.setProperty("client.product.version", "1.0");

        HBCIUtils.init(properties, new DkbCallback(config));
        try {
            this.passport = AbstractHBCIPassport.getInstance("PinTan");
            this.handler = new HBCIHandler("300", passport);
            securePassportFile(passportFile);
        } catch (RuntimeException exception) {
            HBCIUtils.done();
            throw exception;
        }
    }

    List<AccountStatements> fetchPendingStatements() {
        List<AccountStatements> results = new ArrayList<>();
        for (Konto account : accounts()) {
            results.add(
                new AccountStatements(
                    account,
                    fetchPendingStatements(account)
                )
            );
        }
        return results;
    }

    List<Konto> accounts() {
        String selection = System.getenv("BANK_STATEMENT_IBANS");
        List<String> requested = selection == null ? null : Arrays.asList(selection.split(","));
        return Arrays.stream(passport.getAccounts())
            .filter(account -> requested == null || requested.contains(account.iban))
            .filter(DkbClient::supportsPdfStatements)
            .peek(DkbAccount::complete)
            .toList();
    }

    void sendReceipt(Statement statement) {
        if (statement.receipt().length == 0) {
            return;
        }
        HBCIJob receipt = handler.newJob(RECEIPT_JOB);
        receipt.setParam(
            "receipt",
            new String(statement.receipt(), Charset.forName(Comm.ENCODING))
        );
        receipt.addToQueue();
        execute(receipt, "Empfangsbestätigung");
    }

    @Override
    public void close() {
        try {
            handler.close();
        } finally {
            HBCIUtils.done();
        }
    }

    private List<Statement> fetchPendingStatements(Konto account) {
        HBCIJob job = handler.newJob(STATEMENT_JOB);
        job.setParam("my", account);
        job.addToQueue();
        execute(job, "Kontoauszug-Abruf");
        return statementsFromResult(account, job);
    }

    private static List<Statement> statementsFromResult(
        Konto account,
        HBCIJob job
    ) {
        GVRKontoauszug result = (GVRKontoauszug) job.getJobResult();
        List<Statement> statements = new ArrayList<>();
        for (GVRKontoauszugEntry entry : result.getEntries()) {
            statements.add(toStatement(account, entry));
        }
        return statements;
    }

    private void execute(HBCIJob job, String operation) {
        HBCIExecStatus status = handler.execute();
        if (!status.isOK() || !job.getJobResult().isOK()) {
            throw new IllegalStateException(operation + " failed.");
        }
    }

    private static Statement toStatement(
        Konto account,
        GVRKontoauszugEntry entry
    ) {
        LocalDate date = toLocalDate(entry.getEndDate());
        if (date == null) {
            date = toLocalDate(entry.getDate());
        }
        if (date == null) {
            throw new IllegalStateException(
                "Missing statement date."
            );
        }

        String iban = firstNonBlank(entry.getIBAN(), account.iban);
        String filename = firstNonBlank(
            entry.getFilename(),
            "Kontoauszug_%d_%d.pdf".formatted(
                entry.getNumber(),
                entry.getYear()
            )
        );
        return new Statement(
            iban,
            entry.getYear(),
            entry.getNumber(),
            date,
            filename,
            requiredBytes(entry.getData(), "PDF"),
            entry.getReceipt() == null
                ? new byte[0]
                : entry.getReceipt()
        );
    }

    private static boolean supportsPdfStatements(Konto account) {
        if (account.allowedGVs == null) {
            return true;
        }
        return ((Collection<?>) account.allowedGVs)
            .stream()
            .map(Object::toString)
            .anyMatch("HKEKP"::equals);
    }

    private static LocalDate toLocalDate(Date date) {
        return date == null
            ? null
            : date
                .toInstant()
                .atZone(ZoneId.systemDefault())
                .toLocalDate();
    }

    private static byte[] requiredBytes(byte[] value, String name) {
        if (value == null || value.length == 0) {
            throw new IllegalStateException(
                "Missing " + name + " data."
            );
        }
        return Arrays.copyOf(value, value.length);
    }

    private static String firstNonBlank(String... values) {
        return Arrays.stream(values)
            .filter(value -> value != null && !value.isBlank())
            .findFirst()
            .orElse(null);
    }

    private static void securePassportFile(Path path) {
        try {
            if (Files.exists(path)) {
                Files.setPosixFilePermissions(
                    path,
                    java.util.Set.of(
                        PosixFilePermission.OWNER_READ,
                        PosixFilePermission.OWNER_WRITE
                    )
                );
            }
        } catch (UnsupportedOperationException exception) {
            // Encryption still applies on non-POSIX filesystems.
        } catch (java.io.IOException exception) {
            throw new IllegalStateException(
                "Cannot secure passport permissions.",
                exception
            );
        }
    }

    record AccountStatements(Konto account, List<Statement> statements) {}
}
