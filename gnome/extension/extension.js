// GNOME Shell imports a module one time in a session, by its path. Thus this
// file only imports the button from the directory that the file code-dir names
// (gnome/ext-install.sh). A disable and an enable then start a new version of
// the button. A new version of this file needs a new login.
import Gio from 'gi://Gio';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

Gio._promisify(Gio.File.prototype, 'load_contents_async');

export default class DaybookExtension extends Extension {
    // An error in enable() sets the state ERROR, and then GNOME Shell does no
    // disable and no enable before the next login. Thus the error goes to the
    // log, and the next `just install-replace` can repair it.
    async enable() {
        const token = this._token = {};
        try {
            const [bytes] = await this.dir.get_child('code-dir').load_contents_async(null);
            const code = this.dir.get_child(new TextDecoder().decode(bytes).trim());
            const {DaybookButton} = await import(code.get_child('button.js').get_uri());
            // A disable came before the end of the import.
            if (this._token !== token)
                return;
            this._button = new DaybookButton(this.path);
            Main.panel.addToStatusArea(this.uuid, this._button);
        } catch (e) {
            console.warn(`daybook cannot start its button: ${e}\n${e.stack}`);
        }
    }

    disable() {
        this._token = null;
        this._button?.destroy();
        this._button = null;
    }
}
