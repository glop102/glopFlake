<?php
// Wiki behaviour carried over from the Docker LocalSettings.php. The NixOS
// mediawiki module writes the paths, database, uploads and secret key
// settings; this file is required at the end of what it generates.

$wgLogos = [ '1x' => "$wgResourceBasePath/images/logo.png" ];

// Off until there is a way to send it: the droplet has no sendmail and $wgSMTP
// is not set. The email settings below do nothing until this is true.
$wgEnableEmail = false;
$wgEnableUserEmail = false;
$wgEmergencyContact = "webmaster@erowiki.net";
$wgPasswordSender = "webmaster@erowiki.net";
$wgEnotifUserTalk = true;
$wgEnotifWatchlist = true;
$wgEmailAuthentication = true;

$wgDBTableOptions = "ENGINE=InnoDB, DEFAULT CHARSET=binary";
$wgMainCacheType = CACHE_ACCEL;
$wgUseInstantCommons = true;
$wgShowExceptionDetails = false;
$wgDeprecationReleaseLimit = "1.x";

$wgRightsPage = "";
$wgRightsUrl = "";
$wgRightsText = "";
$wgRightsIcon = "";

$wgGroupPermissions['*']['edit'] = false;

$wgDefaultSkin = "cosmos";
$wgVectorResponsive = true;
$wgVectorDefaultSkinVersion = '2';
$wgVectorShowSkinPreferences = true;

// The module loads ConfirmEdit itself; this adds the Turnstile captcha
// module. $wgTurnstileSiteKey / $wgTurnstileSecretKey come from secrets.php.
wfLoadExtension( 'ConfirmEdit/Turnstile' );
// Loading the module only makes it available. Without this ConfirmEdit keeps
// its default, a trivial arithmetic question that spam bots solve.
$wgCaptchaClass = 'Turnstile';

// Some spammers still get through Turnstile (it looks like paid solving), and
// each one creates a single page right after signing up: a User: page with a
// link, or a junk article. New accounts may edit existing pages but cannot
// create pages until autoconfirmed. Kept deliberately low to start; raise the
// age/count if spam continues.
// Rights add up across groups. Both '*' and 'user' grant createpage and
// createtalk by default; talk namespaces use createtalk instead of createpage.
$wgGroupPermissions['*']['createpage'] = false;
$wgGroupPermissions['user']['createpage'] = false;
$wgGroupPermissions['autoconfirmed']['createpage'] = true;
$wgGroupPermissions['*']['createtalk'] = false;
$wgGroupPermissions['user']['createtalk'] = false;
$wgGroupPermissions['autoconfirmed']['createtalk'] = true;
$wgAutoConfirmAge = 1 * 86400; // 1 day
$wgAutoConfirmCount = 1;       // 1 edit
// Captcha on page creation too. Autoconfirmed users skip all captchas;
// ConfirmEdit only exempts bots and sysops by default.
$wgCaptchaTriggers['create'] = true;
$wgGroupPermissions['autoconfirmed']['skipcaptcha'] = true;

function makeFooterLink_Url( string $footerText, string $Url ) {
	return \MediaWiki\Html\Html::element( 'a',
		[
			'href' => $Url,
			'rel' => 'noreferrer noopener',
		],
		$footerText
	);
}
$wgHooks['SkinAddFooterLinks'][] = function ( Skin $skin, string $key, array &$footerlinks ) {
	if ( $key === 'places' ) {
		$footerlinks['discord'] = makeFooterLink_Url( "Discord", "https://discord.com/invite/t6WyVJz" );
		$footerlinks['subscribestar_mc'] = makeFooterLink_Url( "SubscribeStar(MC)", "https://subscribestar.adult/magical-camp-games" );
		$footerlinks['patreon_mc'] = makeFooterLink_Url( 'Patreon(MC)', 'https://www.patreon.com/HLFMagicalCamp' );
		$footerlinks['kofi_lba'] = makeFooterLink_Url( 'Kofi(LBA)', 'https://ko-fi.com/W7W1JPDL' );
	}
};
