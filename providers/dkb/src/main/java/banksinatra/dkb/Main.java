package banksinatra.dkb;

import io.github.cdimascio.dotenv.Dotenv;
import java.nio.file.Path;
import java.time.Clock;
import java.util.HashMap;
import java.util.Map;

public final class Main {
    private Main() {}

    public static void main(String[] args) {
        if (!"1".equals(System.getenv("BANK_OWNER_STARTED"))) {
            throw new IllegalStateException("Start the statement reader from the owner batch.");
        }
        try {
            run();
        } catch (Exception exception) {
            System.err.println("DKB statement collection failed: " + exception.getClass().getSimpleName());
            System.exit(1);
        }
    }

    static void run() {
        Config config = Config.from(loadEnvironment(), Clock.systemDefaultZone());
        StatementStore store = new StatementStore(
            config.destination(),
            config.destinationYear()
        );
        Path passportFile = Path.of(
            System.getProperty("user.dir"),
            ".fints-passport"
        );

        int downloaded = 0;
        try (DkbClient client = new DkbClient(config, passportFile)) {
            StatementProcessor processor = new StatementProcessor(
                store,
                client::sendReceipt
            );
            for (
                DkbClient.AccountStatements account :
                client.fetchPendingStatements()
            ) {
                if (processor.processNewest(account.statements()).isPresent()) {
                    downloaded++;
                }
            }
        }
        System.out.printf("Statements saved: %d%n", downloaded);
    }

    private static Map<String, String> loadEnvironment() {
        Dotenv dotenv = Dotenv.configure().ignoreIfMissing().load();
        Map<String, String> values = new HashMap<>(System.getenv());
        dotenv
            .entries()
            .forEach(entry -> values.put(entry.getKey(), entry.getValue()));
        return values;
    }

}
