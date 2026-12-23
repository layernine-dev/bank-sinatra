package banksinatra.dkb;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.util.Date;
import org.kapott.hbci.callback.HBCICallback;
import org.kapott.hbci.callback.HBCICallbackIOStreams;
import org.kapott.hbci.exceptions.HBCI_Exception;
import org.kapott.hbci.passport.HBCIPassport;

final class DkbCallback extends HBCICallbackIOStreams {
    private static final String DKB_BLZ = "12030000";
    private static final String DKB_ENDPOINT = "https://fints.dkb.de/fints";
    private static final String DKB_APP_SECURITY_FUNCTION = "940";

    private final Config config;
    private boolean approvalRequested;

    DkbCallback(Config config) {
        super(
            new PrintStream(java.io.OutputStream.nullOutputStream()),
            new BufferedReader(new InputStreamReader(System.in))
        );
        this.config = config;
    }

    @Override
    public void callback(
        HBCIPassport passport,
        int reason,
        String message,
        int datatype,
        StringBuffer response
    ) {
        switch (reason) {
            case HBCICallback.NEED_COUNTRY -> replace(response, "DE");
            case HBCICallback.NEED_BLZ -> replace(response, DKB_BLZ);
            case HBCICallback.NEED_HOST -> replace(response, DKB_ENDPOINT);
            case HBCICallback.NEED_PORT -> replace(response, "443");
            case HBCICallback.NEED_FILTER -> replace(response, "Base64");
            case HBCICallback.NEED_USERID,
                HBCICallback.NEED_CUSTOMERID -> replace(
                response,
                config.user()
            );
            case HBCICallback.NEED_PT_PIN,
                HBCICallback.NEED_PASSPHRASE_LOAD,
                HBCICallback.NEED_PASSPHRASE_SAVE -> replace(
                response,
                config.password()
            );
            case HBCICallback.NEED_PT_SECMECH -> selectDkbApp(response);
            case HBCICallback.NEED_PT_TANMEDIA -> selectTanMedium(response);
            case HBCICallback.NEED_PT_DECOUPLED -> {
                if (!approvalRequested) {
                    System.out.println(
                        "Bitte den Auftrag jetzt in der DKB-App freigeben. " +
                        "Das Script wartet weiter."
                    );
                    approvalRequested = true;
                }
            }
            case HBCICallback.NEED_PT_DECOUPLED_RETRY -> {
                // The library observes the bank retry interval.
            }
            case HBCICallback.HAVE_INST_MSG -> System.out.println(
                "Bank notice received."
            );
            case HBCICallback.WRONG_PIN -> throw new HBCI_Exception(
                "Credentials rejected."
            );
            case HBCICallback.HAVE_ERROR -> replace(response, "ERR");
            case HBCICallback.NEED_CONNECTION,
                HBCICallback.CLOSE_CONNECTION,
                HBCICallback.USERID_CHANGED,
                HBCICallback.HAVE_CRC_ERROR,
                HBCICallback.HAVE_IBAN_ERROR -> {
                // No response needed.
            }
            case HBCICallback.NEED_PT_TAN -> {
                char[] tan = System.console() == null
                    ? null
                    : System.console().readPassword("%s: ", message);
                if (tan == null || tan.length == 0) {
                    throw new HBCI_Exception(
                        "App approval unavailable."
                    );
                }
                replace(response, new String(tan));
            }
            default -> {
                if (datatype != HBCICallback.TYPE_NONE) {
                    throw new HBCI_Exception(
                        "Unsupported bank prompt (" + reason + ")"
                    );
                }
            }
        }
    }

    @Override
    public synchronized void log(
        String message,
        int level,
        Date date,
        StackTraceElement trace
    ) {
        // Never log raw frames or identifiers.
    }

    @Override
    public synchronized void status(
        HBCIPassport passport,
        int statusTag,
        Object[] details
    ) {
        // Omit account details from progress.
    }

    private static void selectDkbApp(StringBuffer response) {
        String offered = response.toString();
        boolean available = offered
            .lines()
            .flatMap(line -> java.util.Arrays.stream(line.split("\\|")))
            .anyMatch(
                entry ->
                    entry.equals(DKB_APP_SECURITY_FUNCTION) ||
                    entry.startsWith(DKB_APP_SECURITY_FUNCTION + ":")
            );
        if (!available) {
            throw new HBCI_Exception(
                "DKB app method 940 unavailable."
            );
        }
        replace(response, DKB_APP_SECURITY_FUNCTION);
    }

    private static void selectTanMedium(StringBuffer response) {
        String offered = response.toString();
        if (!offered.isBlank() && !offered.contains("|")) {
            return;
        }
        String selected = java.util.Arrays.stream(offered.split("\\|"))
            .filter(value -> !value.isBlank())
            .findFirst()
            .orElse("");
        replace(response, selected);
    }

    private static void replace(StringBuffer target, String value) {
        target.replace(0, target.length(), value);
    }
}
