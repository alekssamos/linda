#include "test.hpp"
int main(int argc, char **argv) {
	if (argc == 2 && std::string_view(argv[1]) == "--loss") {
		keyd::test::lossTests();
		return 0;
	}
	keyd::test::systemTests();
	keyd::test::coreTests();
	keyd::test::serverTests();
}
