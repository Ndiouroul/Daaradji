from init_bootstrap.init_seaweed import SeaweedInitializer
from init_bootstrap.init_arango import ArangoInitializer
from init_bootstrap.init_postgres import PostgresInitializer
from init_bootstrap.init_redpanda import RedpandaInitializer
from init_bootstrap.init_mail import MailInitializer




def main():
    """
    Entry point of the bootstrap_flask container.

    Responsibilities:
    - orchestrate initialization steps
    - ensure system is ready
    - exit cleanly
    """

    print("🚀 =========================")
    print("🚀 DASH BOOTSTRAP STARTING")
    print("🚀 =========================")

    try:
        # =========================
        # SEAWEEDFS INITIALIZATION
        # =========================
        seaweed_initializer = SeaweedInitializer()
        seaweed_initializer.run()

        # =========================
        # ARANGO INITIALIZATION
        # =========================
        arango_initializer = ArangoInitializer()
        arango_initializer.run()

        postgres_initializer = PostgresInitializer()
        postgres_initializer.run()

        redpanda_initializer = RedpandaInitializer()
        redpanda_initializer.run()

        mail_initializer = MailInitializer()
        mail_initializer.run()



        print("🎉 =========================")
        print("🎉 BOOTSTRAP SUCCESS")
        print("🎉 SYSTEM READY")
        print("🎉 =========================")

    except Exception as e:
        print("❌ BOOTSTRAP FAILED")
        print("❌ SYSTEM NOT READY")
        raise e


if __name__ == "__main__":
    main()
