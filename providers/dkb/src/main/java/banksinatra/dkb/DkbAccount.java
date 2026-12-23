package banksinatra.dkb;

import org.kapott.hbci.manager.BankInfo;
import org.kapott.hbci.manager.HBCIUtils;
import org.kapott.hbci.structures.Konto;

final class DkbAccount {
    private static final String DKB_BIC = "BYLADEM1001";

    private DkbAccount() {}

    static void complete(Konto account) {
        if (account.country == null || account.country.isBlank()) {
            account.country = "DE";
        }
        if (account.blz == null || account.blz.isBlank()) {
            account.blz = "12030000";
        }
        if (account.bic == null || account.bic.isBlank()) {
            BankInfo bank = HBCIUtils.getBankInfo(account.blz);
            account.bic = bank == null || bank.getBic() == null
                ? DKB_BIC
                : bank.getBic();
        }
    }
}
