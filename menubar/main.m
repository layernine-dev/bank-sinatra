#import <Cocoa/Cocoa.h>
#import "menu.h"

static const CGFloat width = 380;

@interface List : NSView
@end
@implementation List
- (BOOL)isFlipped { return YES; }
@end

static NSTextField *label(NSView *view, NSRect frame, NSString *text, NSFont *font) {
    NSTextField *field = [NSTextField labelWithString:text];
    field.frame = frame;
    field.font = font;
    field.lineBreakMode = NSLineBreakByTruncatingTail;
    field.maximumNumberOfLines = 1;
    field.toolTip = text;
    [view addSubview:field];
    return field;
}

static NSString *money(NSDictionary *entry) {
    NSNumberFormatter *f = [NSNumberFormatter new];
    f.locale = [NSLocale localeWithLocaleIdentifier:@"de_DE"];
    f.numberStyle = NSNumberFormatterCurrencyStyle;
    f.currencyCode = entry[@"currency"];
    NSDecimalNumber *value = [NSDecimalNumber decimalNumberWithString:[entry[@"amount"] description]];
    return [f stringFromNumber:value] ?: @"–";
}

static NSString *day(NSString *stamp) {
    if (![stamp isKindOfClass:NSString.class] || stamp.length < 10) return @"–";
    return [NSString stringWithFormat:@"%@.%@.%@", [stamp substringWithRange:NSMakeRange(8,2)],
        [stamp substringWithRange:NSMakeRange(5,2)], [stamp substringToIndex:4]];
}

@interface Menu : NSObject <NSApplicationDelegate, NSURLSessionTaskDelegate, NSPopoverDelegate>
@end

@implementation Menu {
    NSStatusItem *item;
    NSPopover *panel;
    NSPopUpButton *picker;
    NSScrollView *scroll;
    NSTextField *status;
    NSURL *base;
    NSURLSession *session;
    NSTimer *timer;
    NSArray *profiles;
    NSInteger selected, expanded, failures;
    BOOL loading;
}

- (NSButton *)button:(NSString *)symbol title:(NSString *)title x:(CGFloat)x action:(SEL)action {
    NSButton *button = [NSButton buttonWithImage:[NSImage imageWithSystemSymbolName:symbol
        accessibilityDescription:title] target:self action:action];
    button.frame = NSMakeRect(x, 8, 28, 28);
    button.bordered = NO;
    button.toolTip = title;
    [panel.contentViewController.view addSubview:button];
    return button;
}

- (void)applicationDidFinishLaunching:(NSNotification *)note {
    base = [NSURL URLWithString:[NSUserDefaults.standardUserDefaults stringForKey:@"ServerURL"] ?: @""];
    item = [NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
    item.button.image = [NSImage imageWithSystemSymbolName:@"building.columns" accessibilityDescription:@"Bank Sinatra"];
    item.button.imagePosition = NSImageLeft;
    item.button.font = [NSFont monospacedDigitSystemFontOfSize:11 weight:NSFontWeightSemibold];
    item.button.target = self;
    item.button.action = @selector(toggle);
    panel = [NSPopover new];
    panel.delegate = self;
    panel.behavior = NSPopoverBehaviorTransient;
    panel.contentViewController = [NSViewController new];
    NSView *view = [[NSView alloc] initWithFrame:NSMakeRect(0,0,width,458)];
    panel.contentViewController.view = view;
    picker = [[NSPopUpButton alloc] initWithFrame:NSMakeRect(12,414,width-24,32) pullsDown:NO];
    picker.target = self;
    picker.action = @selector(selectProfile);
    [view addSubview:picker];
    scroll = [[NSScrollView alloc] initWithFrame:NSMakeRect(0,44,width,362)];
    scroll.hasVerticalScroller = YES;
    scroll.drawsBackground = NO;
    [view addSubview:scroll];
    status = label(view, NSMakeRect(16,12,250,19), @"", [NSFont systemFontOfSize:12]);
    status.textColor = NSColor.secondaryLabelColor;
    [self button:@"arrow.clockwise" title:@"Übersicht aktualisieren" x:270 action:@selector(refresh)];
    [self button:@"safari" title:@"Bank Sinatra öffnen" x:304 action:@selector(openSite)];
    [self button:@"power" title:@"Beenden" x:338 action:@selector(quit)];
    NSURLSessionConfiguration *config = NSURLSessionConfiguration.ephemeralSessionConfiguration;
    config.URLCache = nil;
    config.HTTPCookieStorage = nil;
    config.timeoutIntervalForResource = 20;
    session = [NSURLSession sessionWithConfiguration:config delegate:self delegateQueue:NSOperationQueue.mainQueue];
    [NSWorkspace.sharedWorkspace.notificationCenter addObserver:self selector:@selector(wake:)
        name:NSWorkspaceDidWakeNotification object:nil];
    [self refresh];
}

- (void)URLSession:(NSURLSession *)s task:(NSURLSessionTask *)task
    willPerformHTTPRedirection:(NSHTTPURLResponse *)response newRequest:(NSURLRequest *)request
    completionHandler:(void (^)(NSURLRequest *))completion {
    completion(nil);
}

- (void)wake:(NSNotification *)note { [self refresh]; }
- (void)quit { [NSApp terminate:nil]; }
- (void)openSite {
    if (base) [NSWorkspace.sharedWorkspace openURL:base];
}
- (void)toggle {
    if (panel.shown) { [panel performClose:nil]; return; }
    [self refresh];
    [panel showRelativeToRect:item.button.bounds ofView:item.button preferredEdge:NSMinYEdge];
}
- (void)popoverDidClose:(NSNotification *)note {
    scroll.documentView = nil;
    [picker removeAllItems];
    profiles = nil;
}
- (void)selectProfile {
    selected = picker.indexOfSelectedItem;
    expanded = -1;
    [self render];
}
- (void)expand:(NSButton *)sender {
    expanded = expanded == sender.tag ? -1 : sender.tag;
    [self render];
}

- (void)render {
    List *list = [[List alloc] initWithFrame:NSMakeRect(0,0,width,1)];
    CGFloat y = 0, reveal = 0;
    NSFont *normal = [NSFont systemFontOfSize:13 weight:NSFontWeightMedium];
    NSFont *small = [NSFont systemFontOfSize:11];
    NSArray *accounts = profiles[selected][@"accounts"];
    for (NSInteger i = 0; i < accounts.count; i++) {
        NSDictionary *account = accounts[i];
        NSInteger count = [account[@"unread"] integerValue];
        NSArray *balances = account[@"balances"];
        CGFloat height = MAX(46, 12 + 19 * (NSInteger)balances.count);
        label(list, NSMakeRect(16,y+5,189,19), account[@"name"], normal);
        NSString *detail = [@"Stand " stringByAppendingString:day(account[@"updated"])];
        if (count) detail = [detail stringByAppendingFormat:@"   ·   %ld ungelesen %@", count, expanded == i ? @"⌃" : @"⌄"];
        label(list, NSMakeRect(16,y+25,195,16), detail, small).textColor =
            count ? NSColor.controlAccentColor : NSColor.secondaryLabelColor;
        for (NSInteger j = 0; j < MAX(1,(NSInteger)balances.count); j++) {
            NSString *amount = balances.count ? money(balances[j]) : @"–";
            NSTextField *field = label(list, NSMakeRect(209,y+6+j*19,150,19), amount,
                [NSFont monospacedDigitSystemFontOfSize:13 weight:NSFontWeightMedium]);
            field.alignment = NSTextAlignmentRight;
            if ([amount hasPrefix:@"-"]) field.textColor = NSColor.systemRedColor;
        }
        if (count) {
            NSButton *hit = [NSButton buttonWithTitle:@"" target:self action:@selector(expand:)];
            hit.frame = NSMakeRect(0,y,width,height);
            hit.transparent = YES;
            hit.tag = i;
            hit.accessibilityLabel = [NSString stringWithFormat:@"%@, %@", account[@"name"], detail];
            hit.toolTip = account[@"name"];
            [list addSubview:hit];
        }
        y += height;
        if (expanded == i) {
            reveal = y - height;
            for (NSDictionary *row in account[@"preview"]) {
                NSString *name = [row[@"name"] length] ? row[@"name"] : @"Buchung";
                label(list, NSMakeRect(28,y,190,18), name, [NSFont systemFontOfSize:12]);
                label(list, NSMakeRect(220,y,139,18), money(row), [NSFont monospacedDigitSystemFontOfSize:12
                    weight:NSFontWeightRegular]).alignment = NSTextAlignmentRight;
                NSString *date = day(row[@"booking_date"]);
                if (![row[@"booked"] boolValue]) date = [date stringByAppendingString:@" · Vorgemerkt"];
                label(list, NSMakeRect(28,y+17,280,16), date, small).textColor = NSColor.secondaryLabelColor;
                y += 38;
            }
            NSInteger more = count - (NSInteger)[account[@"preview"] count];
            if (more > 0) {
                label(list, NSMakeRect(28,y,310,18), [NSString stringWithFormat:@"%ld weitere im Browser", more], small);
                y += 24;
            }
        }
        NSBox *line = [[NSBox alloc] initWithFrame:NSMakeRect(16,y,width-36,1)];
        line.boxType = NSBoxSeparator;
        [list addSubview:line];
        y += 5;
    }
    if (!accounts.count) label(list, NSMakeRect(16,12,300,20), @"Keine Konten", normal);
    CGFloat offset = scroll.documentView ? scroll.contentView.bounds.origin.y : 0;
    list.frame = NSMakeRect(0,0,width,MAX(y,362));
    scroll.documentView = list;
    [list scrollPoint:NSMakePoint(0,offset)];
    if (expanded >= 0) [list scrollRectToVisible:NSMakeRect(0,reveal,1,265)];
}

- (void)refresh {
    if (loading) return;
    [timer invalidate];
    profiles = nil;
    scroll.documentView = nil;
    [picker removeAllItems];
    picker.enabled = NO;
    status.stringValue = @"Übersicht wird geladen …";
    if (![base.scheme.lowercaseString isEqual:@"https"] || !base.host.length || base.user || base.password) {
        base = nil;
        status.stringValue = @"HTTPS-Adresse fehlt";
        item.button.title = @" !";
        return;
    }
    loading = YES;
    NSURL *url = [base URLByAppendingPathComponent:@"api/v1/overview"];
    [[session dataTaskWithURL:url completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
        self->loading = NO;
        NSInteger code = [(NSHTTPURLResponse *)response statusCode];
        id result = !error && code == 200 && data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
        [self receive:result code:code];
    }] resume];
}

- (void)receive:(id)result code:(NSInteger)code {
    int64_t until = -1;
    if (![result isKindOfClass:NSDictionary.class] || ![result[@"version"] isEqual:@1] ||
        ![result[@"profiles"] isKindOfClass:NSArray.class] || ![result[@"profiles"] count]) {
        failures++;
        status.stringValue = code == 403 ? @"Zugriff verweigert" : @"Übersicht nicht verfügbar";
        item.button.title = @" !";
    } else {
        failures = 0;
        profiles = result[@"profiles"];
        expanded = -1;
        if (selected >= profiles.count) selected = 0;
        NSMutableData *counts = [NSMutableData data];
        for (NSDictionary *profile in profiles) {
            int32_t count = 0;
            for (NSDictionary *account in profile[@"accounts"]) count += [account[@"unread"] intValue];
            if ([profile[@"badge"] boolValue]) [counts appendBytes:&count length:sizeof count];
            if (panel.shown) {
                NSString *title = profile[@"name"];
                if (count) title = [title stringByAppendingFormat:@"   ·   %d ungelesen", count];
                [picker addItemWithTitle:title];
            }
        }
        int total = bank_badge(counts.bytes, counts.length / sizeof(int32_t));
        item.button.title = total >= 100 ? @" 99+" : total ? [NSString stringWithFormat:@" %d", total] : @"";
        if (panel.shown) {
            [picker selectItemAtIndex:selected];
            picker.enabled = profiles.count > 1;
            [self render];
        } else profiles = nil;
        NSDateFormatter *clock = [NSDateFormatter new];
        clock.dateFormat = @"HH:mm";
        status.stringValue = [@"Geprüft " stringByAppendingString:[clock stringFromDate:NSDate.date]];
        if ([result[@"next_at"] isKindOfClass:NSNumber.class]) {
            NSDate *next = [NSDate dateWithTimeIntervalSince1970:[result[@"next_at"] doubleValue]];
            until = MAX(0, next.timeIntervalSinceNow);
            status.stringValue = [status.stringValue stringByAppendingFormat:@"   ·   Abruf %@", [clock stringFromDate:next]];
        }
    }
    item.button.toolTip = status.stringValue;
    timer = [NSTimer scheduledTimerWithTimeInterval:bank_delay(until, (int)failures)
        repeats:NO block:^(NSTimer *t) { [self refresh]; }];
    timer.tolerance = 15;
}
@end

int main(void) {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        __attribute__((objc_precise_lifetime)) Menu *delegate = [Menu new];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
