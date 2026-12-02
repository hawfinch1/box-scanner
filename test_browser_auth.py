import time
import unittest
from unittest.mock import Mock, patch

import browser_auth
from paper_client import AccountClient, AccountError, AuthRefreshPending


class BrowserAuthTests(unittest.TestCase):
    config = {'url':'https://example.supabase.co','anon_key':'sb_publishable_test'}

    def event(self, **changes):
        return dict(id='event-one',status='signed_in',session={
            'access_token':'access-test','refresh_token':'refresh-test','expires_at':time.time()+3600},
            remembered=True,**changes)

    def test_restore_trusts_verified_user_and_loads_own_settings(self):
        state={}
        client=Mock(); client.user.return_value={'id':'verified-id','email':'verified@example.test'}
        client.rows.return_value=[{'settings':{'history_count':2500}}]
        with patch.object(browser_auth.st,'session_state',state),patch.object(browser_auth,'AccountClient',return_value=client):
            self.assertTrue(browser_auth.process_event(self.event(),self.config))
            self.assertEqual(state['paper_auth']['user']['id'],'verified-id')
            self.assertEqual(state['paper_restore_settings']['history_count'],2500)
            self.assertTrue(state['paper_auth']['_browser_managed'])
            self.assertFalse(browser_auth.process_event(self.event(),self.config))
            client.user.assert_called_once()

    def test_stale_initial_event_cannot_cancel_new_login(self):
        state={'browser_auth_command':{'id':'new-command','action':'seed'},'paper_auth':{'access_token':'new-login'}}
        with patch.object(browser_auth.st,'session_state',state):
            self.assertFalse(browser_auth.process_event({'id':'old','status':'signed_out'},self.config))
        self.assertIn('paper_auth',state)

    def test_logout_clears_user_state_and_command_on_browser_ack(self):
        state={'paper_auth':{'user':{'id':'a'}},'paper_section':'계좌 현황','paper_holdings_a':'selection',
               'paper_condition_document':{'private':'user-a-presets'},'paper_condition_choice':'user-a-choice',
               'browser_auth_command':{'id':'out','action':'logout'}}
        with patch.object(browser_auth.st,'session_state',state):
            self.assertTrue(browser_auth.process_event({'id':'done','status':'signed_out','command_id':'out'},self.config))
        self.assertFalse(any(k.startswith('paper_') for k in state))
        self.assertNotIn('browser_auth_command',state)

    def test_network_failure_does_not_erase_session(self):
        previous={'user':{'id':'old'}}
        state={'paper_auth':previous}
        client=Mock();client.user.side_effect=AccountError('network unavailable')
        with patch.object(browser_auth.st,'session_state',state),patch.object(browser_auth,'AccountClient',return_value=client):
            with self.assertRaises(AccountError):browser_auth.process_event(self.event(),self.config)
        self.assertIs(state['paper_auth'],previous)

    def test_browser_sdk_owns_refresh_no_second_server_rotation(self):
        auth={'access_token':'access-test','refresh_token':'refresh-test','expires_at':time.time()-1,'_browser_managed':True}
        client=AccountClient(self.config,auth)
        with patch.object(client,'request') as request:
            with self.assertRaises(AuthRefreshPending):client.token()
            request.assert_not_called()

    def test_malformed_browser_session_never_becomes_authenticated(self):
        state={}
        event=self.event();event['session']['expires_at']='not-a-time'
        with patch.object(browser_auth.st,'session_state',state):
            with self.assertRaises(AccountError):browser_auth.process_event(event,self.config)
        self.assertNotIn('paper_auth',state)
