from django.db import migrations


class Migration(migrations.Migration):
    """Step 3 of 3: the old Metadata link goes, and `version_element` takes the name `element`.

    The reverse re-adds the old column as nullable. Its links are restored by step 2 where a row has a match; the
    reverse of step 1 (NOT NULL) then fails only if a row without a match is left.
    """

    dependencies = [
        ("vitrina_uapi", "0012_requesthistorychanges_element_backfill"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="requesthistorychanges",
            name="element",
        ),
        migrations.RenameField(
            model_name="requesthistorychanges",
            old_name="version_element",
            new_name="element",
        ),
    ]
